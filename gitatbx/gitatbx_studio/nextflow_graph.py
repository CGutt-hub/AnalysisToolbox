from __future__ import annotations

import ast
import os
from pathlib import Path
import re
import shutil
from typing import Dict, List, Optional, Set, Tuple, cast

from studio_models import (
    ParamValue,
    PipelineIssue,
    PipelineNodeData,
    ResolvedArgBinding,
    iter_files_safe,
)


class ConfigDocument:
    PARAM_LINE_RE = re.compile(r"^\s*(?:params\.)?([A-Za-z0-9_]+)\s*=\s*(.+?)\s*(?://.*)?$")
    PARAMS_TEMPLATE_RE = re.compile(
        r"\$\{\s*params\.([A-Za-z0-9_]+)\s*\}|\bparams\.([A-Za-z0-9_]+)\b"
    )

    def __init__(self, path: Path) -> None:
        self.path: Path = path
        self.lines: List[str] = []
        self.raw_templates: Dict[str, str] = {}
        self.params: Dict[str, ParamValue] = {}
        self.line_index_by_key: Dict[str, int] = {}
        self.reload()

    def reload(self) -> None:
        raw_text = self.path.read_text(encoding="utf-8", errors="replace")
        self.lines = raw_text.splitlines()
        self.raw_templates.clear()
        self.params.clear()
        self.line_index_by_key.clear()

        for idx, line in enumerate(self.lines):
            stripped = line.strip()
            if not stripped or stripped.startswith("//") or stripped.startswith("/*"):
                continue
            match = self.PARAM_LINE_RE.match(line)
            if match is not None:
                key: str = match.group(1)
                if key in {"params", "include", "process", "workflow"}:
                    continue
                raw_val: str = match.group(2).strip().rstrip(",")
                self.line_index_by_key[key] = idx
                self.raw_templates[key] = self._strip_quotes(raw_val)
                self.params[key] = self._parse_literal(raw_val)

    @staticmethod
    def _strip_quotes(raw: str) -> str:
        c = raw.strip()
        if (c.startswith("'") and c.endswith("'")) or (
            c.startswith('"') and c.endswith('"')
        ):
            return c[1:-1]
        return c

    @classmethod
    def _parse_literal(cls, raw: str) -> ParamValue:
        cleaned = raw.strip()
        if cleaned.lower() == "true":
            return True
        if cleaned.lower() == "false":
            return False
        if re.fullmatch(r"-?\d+", cleaned):
            return int(cleaned)
        if re.fullmatch(r"-?\d+\.\d+", cleaned):
            return float(cleaned)
        if (cleaned.startswith("'") and cleaned.endswith("'")) or (
            cleaned.startswith('"') and cleaned.endswith('"')
        ):
            return cleaned[1:-1]
        return cleaned

    @staticmethod
    def _format_literal(val: ParamValue) -> str:
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, (int, float)):
            return str(val)
        if "${" in val:
            escaped_double = val.replace('"', '\\"')
            return f'"{escaped_double}"'
        escaped_single = val.replace("'", "\\'")
        return f"'{escaped_single}'"

    @staticmethod
    def infer_default_for_key(key: str) -> ParamValue:
        low = key.lower()
        if low.startswith(("is_", "has_", "use_", "enable_", "skip_", "flag_")):
            return False
        if any(tok in low for tok in ("window", "win", "size", "count", "num", "n_", "step", "k_")):
            return 0
        if any(tok in low for tok in ("rate", "freq", "hz", "thresh", "threshold", "alpha", "ratio")):
            return 0.0
        return ""

    def ensure_params(self, keys: List[str]) -> bool:
        added = False
        for key in keys:
            clean_key = key.strip()
            if clean_key and clean_key not in self.params:
                self.set_param(clean_key, self.infer_default_for_key(clean_key))
                added = True
        if added:
            self.save()
        return added

    def set_param(self, key: str, value: ParamValue) -> None:
        clean_key = str(key)
        self.params[clean_key] = value
        if isinstance(value, str):
            self.raw_templates[clean_key] = value
        formatted = self._format_literal(value)
        line_idx = self.line_index_by_key.get(clean_key)
        if line_idx is not None and 0 <= line_idx < len(self.lines):
            line = self.lines[line_idx]
            eq_pos = line.find("=")
            if eq_pos != -1:
                prefix = line[: eq_pos + 1]
                rest = line[eq_pos + 1 :]
                comment_match = re.search(r"(\s*//.*)$", rest)
                suffix = comment_match.group(1) if comment_match is not None else ""
                self.lines[line_idx] = f"{prefix} {formatted}{suffix}"
                return
        self.line_index_by_key[clean_key] = len(self.lines)
        self.lines.append(f"params.{clean_key} = {formatted}")

    def sync_args_string_variables(self) -> None:
        for key, tmpl in list(self.raw_templates.items()):
            clean_key = str(key)
            if "${params." not in tmpl and "params." not in tmpl:
                continue

            def _repl(match: re.Match[str]) -> str:
                ref_key: str = match.group(1) or match.group(2) or ""
                if ref_key in self.params:
                    return str(self.params[ref_key])
                return match.group(0)

            rendered = self.PARAMS_TEMPLATE_RE.sub(_repl, tmpl)
            self.params[clean_key] = rendered
            line_idx = self.line_index_by_key.get(clean_key)
            if line_idx is not None and 0 <= line_idx < len(self.lines):
                line = self.lines[line_idx]
                eq_pos = line.find("=")
                if eq_pos != -1:
                    prefix = line[: eq_pos + 1]
                    rest = line[eq_pos + 1 :]
                    comment_match = re.search(r"(\s*//.*)$", rest)
                    suffix = comment_match.group(1) if comment_match is not None else ""
                    self.lines[line_idx] = (
                        f"{prefix} {self._format_literal(rendered)}{suffix}"
                    )

    def save(self) -> None:
        self.path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")


class PythonScriptParamScanner:
    PARAM_ATTR_RE = re.compile(
        r"\b(?:params|cfg|config|args|opts|options)\.(?:get\s*\(\s*['\"]([A-Za-z0-9_]+)['\"]|([A-Za-z0-9_]+))\b"
    )
    PARAM_SUBSCRIPT_RE = re.compile(
        r"\b(?:params|cfg|config|args|opts|options)\s*\[\s*['\"]([A-Za-z0-9_]+)['\"]\s*\]"
    )
    ADD_ARG_RE = re.compile(r"\.add_argument\s*\(\s*['\"]--([A-Za-z0-9_-]+)['\"]")
    _CACHE: Dict[Tuple[str, int], List[str]] = {}

    @classmethod
    def scan_script(cls, script_path: Path) -> List[str]:
        if not script_path.exists() or not script_path.is_file():
            return []
        try:
            st = script_path.stat()
            cache_key = (str(script_path.resolve()), st.st_mtime_ns)
            cached = cls._CACHE.get(cache_key)
            if cached is not None:
                return list(cached)
            source = script_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []

        found: List[str] = []

        def add_key(raw_key: Optional[str]) -> None:
            if not raw_key:
                return
            normalized: str = raw_key.replace("-", "_").strip()
            if not normalized or normalized.startswith("_"):
                return
            if normalized in {
                "parse_args",
                "parse_known_args",
                "add_argument",
                "print_help",
                "items",
                "keys",
                "values",
                "update",
                "copy",
                "to_dict",
            }:
                return
            if normalized not in found:
                found.append(normalized)

        try:
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    if node.value.id in {"params", "cfg", "config", "args", "opts", "options"}:
                        add_key(node.attr)
                elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
                    if node.value.id in {"params", "cfg", "config", "args", "opts", "options"}:
                        slc = node.slice
                        if isinstance(slc, ast.Constant) and isinstance(slc.value, str):
                            add_key(slc.value)
        except SyntaxError:
            pass

        for match in cls.PARAM_ATTR_RE.finditer(source):
            add_key(match.group(1) or match.group(2))

        for match in cls.PARAM_SUBSCRIPT_RE.finditer(source):
            add_key(match.group(1))

        for match in cls.ADD_ARG_RE.finditer(source):
            add_key(match.group(1))

        cls._CACHE[cache_key] = list(found)
        return found


class PipelineGraphDocument:
    INCLUDE_ALIAS_RE = re.compile(r"([A-Za-z0-9_]+)\s+as\s+([A-Za-z0-9_]+)\s*;?")
    INCLUDE_SINGLE_RE = re.compile(
        r"^\s*include\s*\{\s*([A-Za-z0-9_]+)\s*\}\s*from\s*['\"]([^'\"]+)['\"]"
    )
    CALL_ASSIGN_RE = re.compile(
        r"^\s*([A-Za-z0-9_]+)\s*=\s*([A-Za-z0-9_]+)\s*\((.*)\)\s*(?:\.([A-Za-z0-9_]+))?\s*$"
    )
    CALL_VOID_RE = re.compile(r"^\s*([A-Za-z0-9_]+)\s*\((.*)\)\s*$")
    VAR_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$")
    PARAMS_REF_RE = re.compile(
        r"\$\{\s*params\.([A-Za-z0-9_]+)\s*\}|\bparams\.([A-Za-z0-9_]+)\b"
    )
    PY_SCRIPT_RE = re.compile(r"""['"]([^'"]*\.py)['"]""")
    LITERAL_PATH_RE = re.compile(r"""['"]([^'"]+\.[A-Za-z0-9_]+)['"]""")
    MANUAL_EDGE_RE = re.compile(r"//\s*@edge:\s*([A-Za-z0-9_]+)\s*->\s*([A-Za-z0-9_]+)")
    WORK_TASK_RE = re.compile(r"\bwork/([0-9a-f]{2}/[0-9a-f]{6,})\b", re.IGNORECASE)

    DATA_FILE_SUFFIXES: Set[str] = {
        ".parquet",
        ".fif",
        ".csv",
        ".tsv",
        ".json",
        ".h5",
        ".hdf5",
        ".mat",
        ".npy",
        ".npz",
        ".txt",
        ".log",
    }
    NON_IO_FILENAMES: Set[str] = {
        ".command.begin",
        ".command.err",
        ".command.log",
        ".command.out",
        ".command.run",
        ".command.sh",
        ".command.stub",
        ".exitcode",
    }

    def __init__(self, nf_path: Path, config_doc: Optional[ConfigDocument] = None) -> None:
        self.nf_path: Path = nf_path
        self.config_doc: Optional[ConfigDocument] = config_doc
        self.alias_to_process: Dict[str, str] = {}
        self.nodes: List[PipelineNodeData] = []
        self.edges: List[Tuple[str, str]] = []
        self.log_files: List[Path] = []
        self.validation_issues: List[PipelineIssue] = []
        self.reload()

    def _safe_resolve(self, candidate: Path) -> Optional[Path]:
        try:
            return candidate.resolve() if not candidate.is_absolute() else candidate
        except OSError:
            return None

    @classmethod
    def _extract_param_keys(cls, expr: str) -> List[str]:
        keys: List[str] = []
        for m in cls.PARAMS_REF_RE.finditer(expr):
            key: str = (m.group(1) or m.group(2) or "").strip()
            if key and key not in keys:
                keys.append(key)
        return keys

    @staticmethod
    def _classify_node_kind(alias_name: str, proc_type: str) -> str:
        up = f"{alias_name} {proc_type}".upper()
        for kind in (
            "DISCOVERY",
            "CHANNEL_L1",
            "CHANNEL_L2",
            "CONCAT",
            "JOIN",
            "SPLIT",
            "FINALIZE",
        ):
            if kind in up:
                return kind
        return "MODULE"

    def _resolve_param_to_paths(self, raw_val: ParamValue) -> List[Path]:
        if not isinstance(raw_val, str) or not raw_val.strip():
            return []
        base_dir = self.nf_path.parent
        paths: List[Path] = []

        for token in re.split(r"[,;]", raw_val):
            s_tok = token.strip().strip("'\"")
            if not s_tok or "${" in s_tok:
                continue
            if "*" in s_tok or "?" in s_tok or "[" in s_tok:
                try:
                    matches = (
                        sorted(base_dir.glob(s_tok))
                        if not Path(s_tok).is_absolute()
                        else sorted(Path("/").glob(s_tok.lstrip("/")))
                    )
                    for match_p in matches:
                        if (
                            match_p.is_file()
                            and match_p.suffix.lower() != ".py"
                            and match_p not in paths
                        ):
                            paths.append(match_p)
                except OSError:
                    pass
            else:
                resolved = self._safe_resolve(base_dir / s_tok)
                if (
                    resolved is not None
                    and resolved.exists()
                    and resolved.is_file()
                    and resolved.suffix.lower() != ".py"
                    and resolved not in paths
                ):
                    paths.append(resolved)
        return paths

    def _expand_arg_param_keys(self, arg_expr: str) -> Tuple[List[str], List[str]]:
        direct_keys = self._extract_param_keys(arg_expr)
        unpacked_keys: List[str] = []
        args_container_keys: List[str] = []

        def add_key(k: str) -> None:
            clean_k = str(k).strip()
            if clean_k and clean_k not in unpacked_keys:
                unpacked_keys.append(clean_k)

        for dk in direct_keys:
            if self.config_doc is not None and dk in self.config_doc.raw_templates:
                nested = self._extract_param_keys(self.config_doc.raw_templates[dk])
                if nested:
                    args_container_keys.append(dk)
                    for nk in nested:
                        add_key(nk)
                    continue
            add_key(dk)

        return unpacked_keys, args_container_keys

    def _resolve_arg_binding(
        self,
        arg_expr: str,
        var_to_params: Dict[str, List[str]],
        channel_producers: Dict[str, str],
        list_producer_sets: Dict[str, List[str]],
        node_lookup: Dict[str, PipelineNodeData],
    ) -> ResolvedArgBinding:
        param_keys, _containers = self._expand_arg_param_keys(arg_expr)
        tokens: List[str] = [str(t) for t in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\b", arg_expr)]
        for tok in tokens:
            for pk in var_to_params.get(tok, []):
                if pk not in param_keys:
                    param_keys.append(pk)

        value_parts: List[str] = []
        resolved_files: List[Path] = []

        if self.config_doc is not None:
            for pk in param_keys:
                if pk in self.config_doc.params:
                    pval = self.config_doc.params[pk]
                    value_parts.append(f"params.{pk}={pval!r}")
                    for fpath in self._resolve_param_to_paths(pval):
                        if fpath not in resolved_files:
                            resolved_files.append(fpath)

        for tok in tokens:
            prod_ids = list_producer_sets.get(tok, []) + (
                [channel_producers[tok]] if tok in channel_producers else []
            )
            for pid in prod_ids:
                up_node = node_lookup.get(pid)
                if up_node is not None:
                    for mf in up_node.matched_files:
                        if mf.suffix.lower() != ".py" and mf not in resolved_files:
                            resolved_files.append(mf)

        for m in self.LITERAL_PATH_RE.finditer(arg_expr):
            raw_p: str = m.group(1)
            if not raw_p.endswith(".py") and "*" not in raw_p and "${" not in raw_p:
                res = self._safe_resolve(self.nf_path.parent / raw_p)
                if (
                    res is not None
                    and res.exists()
                    and res.is_file()
                    and res.suffix.lower() != ".py"
                    and res not in resolved_files
                ):
                    resolved_files.append(res)

        resolved_desc = (
            ", ".join(value_parts)
            if value_parts
            else (f"{len(resolved_files)} file(s)" if resolved_files else arg_expr)
        )
        return ResolvedArgBinding(
            arg_expr=arg_expr,
            param_keys=param_keys,
            resolved_value=resolved_desc,
            resolved_paths=resolved_files,
        )

    def _find_scripts_for_node(
        self,
        alias_name: str,
        proc_type: str,
        args_str: str,
        full_nf_text: str,
    ) -> List[Path]:
        base_dir = self.nf_path.parent
        discovered: List[Path] = []

        def add_script(candidate: Path) -> None:
            resolved = self._safe_resolve(candidate)
            if (
                resolved is not None
                and resolved.exists()
                and resolved.is_file()
                and resolved not in discovered
            ):
                discovered.append(resolved)

        for match in self.PY_SCRIPT_RE.finditer(args_str):
            add_script(base_dir / match.group(1))

        for pk in self._extract_param_keys(args_str):
            if self.config_doc is not None and pk in self.config_doc.params:
                pval = str(self.config_doc.params[pk]).strip()
                if pval.endswith(".py"):
                    add_script(base_dir / pval)

        proc_block_re = re.compile(
            rf"\bprocess\s+(?:{re.escape(proc_type)}|{re.escape(alias_name)})\b\s*\{{(.*?)\n\}}",
            flags=re.DOTALL,
        )
        for pmatch in proc_block_re.finditer(full_nf_text):
            for smatch in self.PY_SCRIPT_RE.finditer(pmatch.group(1)):
                add_script(base_dir / smatch.group(1))

        return discovered

    def _record_node_statement(
        self,
        alias_name: str,
        out_var: Optional[str],
        args_str: str,
        full_nf_text: str,
        known_aliases: Set[str],
        channel_producers: Dict[str, str],
        list_producer_sets: Dict[str, List[str]],
        var_to_params: Dict[str, List[str]],
        node_lookup: Dict[str, PipelineNodeData],
        all_detected_keys: List[str],
    ) -> None:
        if alias_name not in known_aliases:
            return

        node_id: str = str(alias_name)
        proc_type: str = str(self.alias_to_process[node_id])
        node_kind = self._classify_node_kind(node_id, proc_type)
        args = self._split_top_level_args(args_str)
        level_tag = self._infer_level(node_id, proc_type, args)

        for raw_tok in set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\b", args_str)):
            var_name = str(raw_tok)
            for prod_id in list_producer_sets.get(var_name, []):
                if prod_id != node_id and (prod_id, node_id) not in self.edges:
                    self.edges.append((prod_id, node_id))
            producer_id = channel_producers.get(var_name)
            if (
                producer_id is not None
                and producer_id != node_id
                and (producer_id, node_id) not in self.edges
            ):
                self.edges.append((producer_id, node_id))

        arg_params: List[str] = []
        container_keys: List[str] = []
        scripts = (
            self._find_scripts_for_node(node_id, proc_type, args_str, full_nf_text)
            if node_kind == "MODULE"
            else []
        )

        for arg_expr in args:
            unpacked, containers = self._expand_arg_param_keys(arg_expr)
            for ck in containers:
                ck_str = str(ck)
                if ck_str not in container_keys:
                    container_keys.append(ck_str)
            for pk in unpacked:
                pk_str = str(pk)
                if pk_str not in arg_params:
                    arg_params.append(pk_str)
            for raw_arg_tok in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\b", arg_expr):
                for pk in var_to_params.get(str(raw_arg_tok), []):
                    if pk not in arg_params:
                        arg_params.append(pk)

        for script_path in scripts:
            for py_key in PythonScriptParamScanner.scan_script(script_path):
                py_key_str = str(py_key)
                if py_key_str not in arg_params:
                    arg_params.append(py_key_str)

        for pk in arg_params:
            if pk not in all_detected_keys:
                all_detected_keys.append(pk)

        bindings: List[ResolvedArgBinding] = []
        arg_inputs: List[Path] = []
        for arg_expr in args:
            binding = self._resolve_arg_binding(
                arg_expr=arg_expr,
                var_to_params=var_to_params,
                channel_producers=channel_producers,
                list_producer_sets=list_producer_sets,
                node_lookup=node_lookup,
            )
            bindings.append(binding)
            for fp in binding.resolved_paths:
                if fp.suffix.lower() != ".py" and fp not in arg_inputs:
                    arg_inputs.append(fp)

        if self.config_doc is not None:
            for pk in arg_params:
                for fp in self._resolve_param_to_paths(self.config_doc.params.get(pk, "")):
                    if fp.suffix.lower() != ".py" and fp not in arg_inputs:
                        arg_inputs.append(fp)

        clean_out_var: Optional[str] = str(out_var).strip() if out_var and out_var.strip() else None
        node_entry = PipelineNodeData(
            node_id=node_id,
            alias=node_id,
            process=proc_type,
            node_kind=node_kind,
            level=level_tag,
            args_raw=args_str,
            out_var=clean_out_var,
            arg_bindings=bindings,
            script_paths=scripts,
            input_files=arg_inputs,
            bound_params=arg_params,
            args_container_keys=container_keys,
        )
        self.nodes.append(node_entry)
        node_lookup[node_id] = node_entry

        if clean_out_var is not None:
            channel_producers[clean_out_var] = node_id
            if arg_params:
                var_to_params[clean_out_var] = list(arg_params)

    def _record_var_assignment(
        self,
        lhs_key: str,
        rhs_val: str,
        channel_producers: Dict[str, str],
        list_producer_sets: Dict[str, List[str]],
        var_to_params: Dict[str, List[str]],
    ) -> None:
        key_str = str(lhs_key).strip()
        if not key_str:
            return
        collected_producers: List[str] = []
        collected_params: List[str] = []

        for pk in self._expand_arg_param_keys(rhs_val)[0]:
            pk_str = str(pk)
            if pk_str not in collected_params:
                collected_params.append(pk_str)

        for raw_tok in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\b", rhs_val):
            tok = str(raw_tok)
            for pk in var_to_params.get(tok, []):
                if pk not in collected_params:
                    collected_params.append(pk)
            for pid in list_producer_sets.get(tok, []):
                if pid not in collected_producers:
                    collected_producers.append(pid)
            prod = channel_producers.get(tok)
            if prod is not None and prod not in collected_producers:
                collected_producers.append(prod)

        if collected_producers:
            list_producer_sets[key_str] = collected_producers
        if collected_params:
            var_to_params[key_str] = collected_params

    def reload(self) -> None:
        text = self.nf_path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()

        self.alias_to_process.clear()
        self.nodes.clear()
        self.edges.clear()

        in_include_block = False
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("include") and "{" in stripped:
                in_include_block = True
            if in_include_block:
                for match in self.INCLUDE_ALIAS_RE.finditer(stripped):
                    proc_name: str = match.group(1)
                    alias_name: str = match.group(2)
                    self.alias_to_process[alias_name] = proc_name
                if "}" in stripped:
                    in_include_block = False
                continue

            single_match = self.INCLUDE_SINGLE_RE.match(stripped)
            if single_match is not None:
                proc_single: str = single_match.group(1)
                self.alias_to_process[proc_single] = proc_single

        wf_match = re.search(r"\bworkflow\s*\{(.*)\}\s*$", text, flags=re.DOTALL)
        body = wf_match.group(1) if wf_match is not None else text

        merged_stmts = self._merge_statements(body)
        channel_producers: Dict[str, str] = {}
        list_producer_sets: Dict[str, List[str]] = {}
        var_to_params: Dict[str, List[str]] = {}
        known_aliases = set(self.alias_to_process.keys())
        node_lookup: Dict[str, PipelineNodeData] = {}
        all_detected_keys: List[str] = []

        for stmt in merged_stmts:
            assign_match = self.CALL_ASSIGN_RE.match(stmt)
            if assign_match is not None:
                self._record_node_statement(
                    alias_name=str(assign_match.group(2)),
                    out_var=str(assign_match.group(1)),
                    args_str=str(assign_match.group(3) or ""),
                    full_nf_text=text,
                    known_aliases=known_aliases,
                    channel_producers=channel_producers,
                    list_producer_sets=list_producer_sets,
                    var_to_params=var_to_params,
                    node_lookup=node_lookup,
                    all_detected_keys=all_detected_keys,
                )
                continue

            void_match = self.CALL_VOID_RE.match(stmt)
            if void_match is not None:
                self._record_node_statement(
                    alias_name=str(void_match.group(1)),
                    out_var=None,
                    args_str=str(void_match.group(2) or ""),
                    full_nf_text=text,
                    known_aliases=known_aliases,
                    channel_producers=channel_producers,
                    list_producer_sets=list_producer_sets,
                    var_to_params=var_to_params,
                    node_lookup=node_lookup,
                    all_detected_keys=all_detected_keys,
                )
                continue

            var_match = self.VAR_ASSIGN_RE.match(stmt)
            if var_match is not None:
                self._record_var_assignment(
                    lhs_key=cast(str, var_match.group(1)),
                    rhs_val=cast(str, var_match.group(2)),
                    channel_producers=channel_producers,
                    list_producer_sets=list_producer_sets,
                    var_to_params=var_to_params,
                )

        for m in self.MANUAL_EDGE_RE.finditer(text):
            s_id: str = m.group(1)
            d_id: str = m.group(2)
            if (
                s_id in node_lookup
                and d_id in node_lookup
                and (s_id, d_id) not in self.edges
            ):
                self.edges.append((s_id, d_id))

        if self.config_doc is not None and all_detected_keys:
            self.config_doc.ensure_params(all_detected_keys)

        self._compute_top_left_to_bottom_right_layout()
        self.scan_results_and_logs()
        self.validate_pipeline()

    def _is_terminal_node(self, node: PipelineNodeData) -> bool:
        if node.node_kind == "FINALIZE":
            return True
        low = f"{node.alias} {node.process} {node.out_var or ''}".lower()
        return any(tok in low for tok in ("finalize", "publish", "export", "summary"))

    def validate_pipeline(self) -> List[PipelineIssue]:
        """Checks parameter/path consistency across the pipeline and structural flow-through."""
        self.validation_issues = []
        for node in self.nodes:
            node.issues.clear()
            node.invalid_params.clear()

        if not self.nodes:
            return self.validation_issues

        node_by_id: Dict[str, PipelineNodeData] = {n.node_id: n for n in self.nodes}
        out_edges: Dict[str, List[str]] = {n.node_id: [] for n in self.nodes}
        in_edges: Dict[str, List[str]] = {n.node_id: [] for n in self.nodes}
        for src, dst in self.edges:
            if src in out_edges and dst in in_edges:
                out_edges[src].append(dst)
                in_edges[dst].append(src)

        # 1. Cycle detection via Kahn's algorithm
        in_deg = {nid: len(preds) for nid, preds in in_edges.items()}
        queue = [nid for nid, d in in_deg.items() if d == 0]
        visited_count = 0
        while queue:
            cur = queue.pop(0)
            visited_count += 1
            for nxt in out_edges[cur]:
                in_deg[nxt] -= 1
                if in_deg[nxt] == 0:
                    queue.append(nxt)
        if visited_count < len(self.nodes):
            cycle_nodes = [n for n in self.nodes if in_deg[n.node_id] > 0]
            for cn in cycle_nodes:
                iss = PipelineIssue(
                    code="CYCLE",
                    message=f"Node '{cn.alias}' is part of a pipeline cycle.",
                    severity="error",
                    node_id=cn.node_id,
                )
                cn.issues.append(iss)
                self.validation_issues.append(iss)

        # 2. Check intermediate dead ends & flow-through
        has_finalize = any(self._is_terminal_node(n) for n in self.nodes)
        for idx, node in enumerate(self.nodes):
            is_last_in_order = idx == len(self.nodes) - 1
            is_terminal = self._is_terminal_node(node)
            has_out = len(out_edges[node.node_id]) > 0
            has_in = len(in_edges[node.node_id]) > 0

            if not has_out and not is_terminal:
                if len(self.nodes) > 1 and not is_last_in_order:
                    iss = PipelineIssue(
                        code="INTERMEDIATE_DEAD_END",
                        message=(
                            f"Intermediate dead end at '{node.alias}': no downstream connection "
                            f"before pipeline finishes"
                            + (" (no FINALIZE step reached)." if has_finalize else ".")
                        ),
                        severity="error",
                        node_id=node.node_id,
                    )
                    node.issues.append(iss)
                    self.validation_issues.append(iss)
                elif len(self.nodes) > 1 and has_finalize:
                    iss = PipelineIssue(
                        code="UNREACHABLE_FINALIZE_FLOW",
                        message=(
                            f"Node '{node.alias}' has no outgoing path toward FINALIZE."
                        ),
                        severity="warning",
                        node_id=node.node_id,
                    )
                    node.issues.append(iss)
                    self.validation_issues.append(iss)

            if len(self.nodes) > 1 and not has_in and not has_out:
                iss = PipelineIssue(
                    code="DISCONNECTED_NODE",
                    message=f"Node '{node.alias}' is disconnected (no incoming or outgoing edges).",
                    severity="warning",
                    node_id=node.node_id,
                )
                node.issues.append(iss)
                self.validation_issues.append(iss)

            # 3. Check script files for MODULE nodes
            if node.node_kind == "MODULE":
                script_refs = list(self.PY_SCRIPT_RE.findall(node.args_raw))
                if script_refs and not node.script_paths:
                    iss = PipelineIssue(
                        code="MISSING_SCRIPT",
                        message=f"Referenced script not found on disk: {', '.join(script_refs)}",
                        severity="error",
                        node_id=node.node_id,
                    )
                    node.issues.append(iss)
                    self.validation_issues.append(iss)

            # 4. Check bound parameters for missing keys, unexpanded templates, and broken paths
            base_dir = self.nf_path.parent
            for key in node.bound_params:
                if self.config_doc is None or key not in self.config_doc.params:
                    node.invalid_params.add(key)
                    iss = PipelineIssue(
                        code="MISSING_PARAM",
                        message=f"params.{key} is not defined in config.",
                        severity="error",
                        node_id=node.node_id,
                        param_keys=[key],
                    )
                    node.issues.append(iss)
                    self.validation_issues.append(iss)
                    continue

                val = self.config_doc.params[key]
                raw_tmpl = self.config_doc.raw_templates.get(key, "")
                low_k = key.lower()

                # Unresolved ${params.*} placeholder
                if isinstance(val, str) and "${" in val:
                    node.invalid_params.add(key)
                    iss = PipelineIssue(
                        code="UNRESOLVED_TEMPLATE",
                        message=f"params.{key} still contains unresolved placeholder '{val}'.",
                        severity="error",
                        node_id=node.node_id,
                        param_keys=[key],
                    )
                    node.issues.append(iss)
                    self.validation_issues.append(iss)
                    continue

                if isinstance(raw_tmpl, str) and "${" in raw_tmpl:
                    for ref_k in self._extract_param_keys(raw_tmpl):
                        if ref_k not in self.config_doc.params:
                            node.invalid_params.add(key)
                            iss = PipelineIssue(
                                code="BROKEN_ARGS_TEMPLATE",
                                message=f"params.{key} references undefined params.{ref_k}.",
                                severity="error",
                                node_id=node.node_id,
                                param_keys=[key],
                            )
                            node.issues.append(iss)
                            self.validation_issues.append(iss)
                            break

                # Required path / file / folder / executable checks
                is_path_param = any(
                    tok in low_k
                    for tok in ("path", "folder", "dir", "file", "pattern", "script", "input", "raw_")
                ) and not any(tok in low_k for tok in ("out_dir", "output_dir", "results_dir", "l1_dir", "l2_dir"))

                if isinstance(val, str):
                    s_val = val.strip().strip("'\"")
                    if is_path_param and not s_val:
                        node.invalid_params.add(key)
                        iss = PipelineIssue(
                            code="EMPTY_REQUIRED_PATH",
                            message=f"params.{key} is empty.",
                            severity="error",
                            node_id=node.node_id,
                            param_keys=[key],
                        )
                        node.issues.append(iss)
                        self.validation_issues.append(iss)
                    elif s_val and is_path_param:
                        if "*" in s_val or "?" in s_val or "[" in s_val:
                            matched = self._resolve_param_to_paths(s_val)
                            if not matched:
                                node.invalid_params.add(key)
                                iss = PipelineIssue(
                                    code="NO_GLOB_MATCHES",
                                    message=f"params.{key} pattern '{s_val}' matched no files.",
                                    severity="error",
                                    node_id=node.node_id,
                                    param_keys=[key],
                                )
                                node.issues.append(iss)
                                self.validation_issues.append(iss)
                        else:
                            cand = Path(s_val)
                            if not cand.is_absolute():
                                cand = (base_dir / cand).resolve()
                            if not cand.exists():
                                node.invalid_params.add(key)
                                iss = PipelineIssue(
                                    code="MISSING_PATH",
                                    message=f"params.{key} target does not exist: '{s_val}'.",
                                    severity="error",
                                    node_id=node.node_id,
                                    param_keys=[key],
                                )
                                node.issues.append(iss)
                                self.validation_issues.append(iss)

                    if "env" in low_k or "exe" in low_k:
                        if not s_val or (
                            "/" not in s_val
                            and shutil.which(s_val) is None
                            and not (base_dir / s_val).exists()
                        ):
                            node.invalid_params.add(key)
                            iss = PipelineIssue(
                                code="MISSING_EXECUTABLE",
                                message=f"params.{key} executable/env '{s_val}' not found.",
                                severity="warning",
                                node_id=node.node_id,
                                param_keys=[key],
                            )
                            node.issues.append(iss)
                            self.validation_issues.append(iss)

                    # Level tag consistency check (e.g. node is L2 but param says L1)
                    if "level" in low_k and s_val:
                        up_v = s_val.upper()
                        if node.level == "L2" and "L1" in up_v and "L2" not in up_v:
                            node.invalid_params.add(key)
                            iss = PipelineIssue(
                                code="LEVEL_MISMATCH",
                                message=f"params.{key} ('{s_val}') conflicts with L2 node '{node.alias}'.",
                                severity="error",
                                node_id=node.node_id,
                                param_keys=[key],
                            )
                            node.issues.append(iss)
                            self.validation_issues.append(iss)
                        elif node.level == "L1" and "L2" in up_v and "L1" not in up_v:
                            node.invalid_params.add(key)
                            iss = PipelineIssue(
                                code="LEVEL_MISMATCH",
                                message=f"params.{key} ('{s_val}') conflicts with L1 node '{node.alias}'.",
                                severity="error",
                                node_id=node.node_id,
                                param_keys=[key],
                            )
                            node.issues.append(iss)
                            self.validation_issues.append(iss)

            # Propagate dead-end issue to upstream producers feeding a dead-end node
            if any(i.code == "INTERMEDIATE_DEAD_END" for i in node.issues):
                for pid in in_edges.get(node.node_id, []):
                    pnode = node_by_id.get(pid)
                    if pnode is not None and not any(
                        i.code == "UPSTREAM_TO_DEAD_END" and i.message.endswith(f"'{node.alias}'.")
                        for i in pnode.issues
                    ):
                        pnode.issues.append(
                            PipelineIssue(
                                code="UPSTREAM_TO_DEAD_END",
                                message=f"Feeds dead-end node '{node.alias}'.",
                                severity="warning",
                                node_id=pnode.node_id,
                            )
                        )

        return self.validation_issues

    def _unique_alias(self, base_name: str) -> str:
        clean = re.sub(r"[^A-Za-z0-9_]", "_", base_name).strip("_") or "step"
        alias = clean if clean.startswith("run_") else f"run_{clean}"
        existing = {n.node_id for n in self.nodes}
        candidate = alias
        idx = 2
        while candidate in existing:
            candidate = f"{alias}_{idx}"
            idx += 1
        return candidate

    def add_module_node_from_script(self, script_path: Path) -> Optional[str]:
        alias_name = self._unique_alias(script_path.stem)
        stub_prefix = alias_name.removeprefix("run_")

        detected_keys = PythonScriptParamScanner.scan_script(script_path)
        if not detected_keys:
            detected_keys = [f"{stub_prefix}_param_1", f"{stub_prefix}_param_2"]

        args_var_key = f"{stub_prefix}_args_str"
        env_key = f"{stub_prefix}_env_exe"
        plot_key = f"{stub_prefix}_plot_type"
        level_key = f"{stub_prefix}_level_tag"
        template_str = " ".join(f"${{params.{k}}}" for k in detected_keys)

        if self.config_doc is not None:
            for k in detected_keys:
                if k not in self.config_doc.params:
                    self.config_doc.set_param(k, ConfigDocument.infer_default_for_key(k))
            for k, def_v in ((env_key, "python3"), (plot_key, "default"), (level_key, "L1")):
                if k not in self.config_doc.params:
                    self.config_doc.set_param(k, def_v)
            self.config_doc.raw_templates[args_var_key] = template_str
            self.config_doc.set_param(args_var_key, template_str)
            self.config_doc.sync_args_string_variables()
            self.config_doc.save()

        try:
            rel_script = os.path.relpath(script_path.resolve(), self.nf_path.parent)
        except ValueError:
            rel_script = str(script_path)

        prev_out = (
            self.nodes[-1].out_var if self.nodes and self.nodes[-1].out_var else "input_signal"
        )
        call_line = (
            f"    {alias_name} = {alias_name}("
            f"params.{env_key}, '{rel_script}', {prev_out}, "
            f"params.{plot_key}, params.{level_key}, params.{args_var_key}).signal"
        )

        nf_text = self.nf_path.read_text(encoding="utf-8", errors="replace")
        wf_match = re.search(r"\bworkflow\s*\{(.*)\}\s*$", nf_text, flags=re.DOTALL)
        if wf_match is not None:
            nf_text = (
                f"{nf_text[: wf_match.start(1)]}{wf_match.group(1).rstrip()}\n"
                f"{call_line}\n{nf_text[wf_match.end(1) :]}"
            )
        else:
            nf_text = f"{nf_text.rstrip()}\nworkflow {{\n{call_line}\n}}\n"

        self.nf_path.write_text(nf_text, encoding="utf-8")
        self.reload()
        return alias_name

    def add_native_node(self, native_proc: str) -> Optional[str]:
        alias_name = self._unique_alias(native_proc.lower())
        stub_prefix = alias_name.removeprefix("run_")
        prev_out = (
            self.nodes[-1].out_var if self.nodes and self.nodes[-1].out_var else "signals_in"
        )

        specs: Dict[str, Tuple[List[str], str]] = {
            "NATIVE_CHANNEL_L1": (
                [
                    f"{stub_prefix}_id",
                    f"{stub_prefix}_raw_input_folder",
                    f"{stub_prefix}_l1_folder",
                    f"{stub_prefix}_file_pattern",
                    f"{stub_prefix}_plot_type",
                ],
                f"{native_proc}(tuple(params.{stub_prefix}_id, params.{stub_prefix}_raw_input_folder, params.{stub_prefix}_l1_folder), params.{stub_prefix}_file_pattern, params.{stub_prefix}_plot_type).signal",
            ),
            "NATIVE_CHANNEL_L2": (
                [f"{stub_prefix}_participant_path", f"{stub_prefix}_file_suffix"],
                f"{native_proc}(params.{stub_prefix}_participant_path, params.{stub_prefix}_file_suffix).signal",
            ),
            "NATIVE_CONCAT": (
                [f"{stub_prefix}_concat_tag", f"{stub_prefix}_level_tag"],
                f"{native_proc}({prev_out}, params.{stub_prefix}_concat_tag, params.{stub_prefix}_level_tag).signal",
            ),
            "NATIVE_JOIN": (
                [
                    f"{stub_prefix}_join_tag",
                    f"{stub_prefix}_level_tag",
                    f"{stub_prefix}_key_column",
                    f"{stub_prefix}_scale_tag",
                ],
                f"{native_proc}({prev_out}, params.{stub_prefix}_join_tag, params.{stub_prefix}_level_tag, params.{stub_prefix}_key_column, params.{stub_prefix}_scale_tag).signal",
            ),
            "NATIVE_SPLIT": (
                [f"{stub_prefix}_full_pattern", f"{stub_prefix}_level_tag", f"{stub_prefix}_target_id_val"],
                f"{native_proc}({prev_out}, params.{stub_prefix}_full_pattern, params.{stub_prefix}_level_tag, params.{stub_prefix}_target_id_val).isolated_file",
            ),
        }
        keys, call_expr = specs.get(
            native_proc,
            (
                [f"{stub_prefix}_level"],
                f"{native_proc}({prev_out}, [], [], params.{stub_prefix}_level).signal",
            ),
        )
        if self.config_doc:
            self.config_doc.ensure_params(keys)

        nf_text = self.nf_path.read_text(encoding="utf-8", errors="replace")
        include_line = (
            f"include {{ {native_proc} as {alias_name} }} from './modules/{native_proc.lower()}.nf'"
        )
        if include_line not in nf_text:
            nf_text = f"{include_line}\n{nf_text}"

        call_line = f"    {alias_name}_out = {call_expr}"
        wf_match = re.search(r"\bworkflow\s*\{(.*)\}\s*$", nf_text, flags=re.DOTALL)
        if wf_match is not None:
            nf_text = (
                f"{nf_text[: wf_match.start(1)]}{wf_match.group(1).rstrip()}\n"
                f"{call_line}\n{nf_text[wf_match.end(1) :]}"
            )
        else:
            nf_text = f"{nf_text.rstrip()}\nworkflow {{\n{call_line}\n}}\n"

        self.nf_path.write_text(nf_text, encoding="utf-8")
        self.reload()
        return alias_name

    def add_directed_edge(self, src_id: str, dst_id: str) -> None:
        if src_id == dst_id:
            return
        nf_text = self.nf_path.read_text(encoding="utf-8", errors="replace")
        marker = f"//@edge: {src_id} -> {dst_id}"
        if marker not in nf_text:
            nf_text = f"{nf_text.rstrip()}\n{marker}\n"
            self.nf_path.write_text(nf_text, encoding="utf-8")
        self.reload()

    @staticmethod
    def _merge_statements(body: str) -> List[str]:
        merged: List[str] = []
        buf = ""
        p_depth = b_depth = 0
        for raw_line in body.splitlines():
            clean = re.sub(r"//.*$", "", raw_line).strip()
            if not clean:
                continue
            buf = f"{buf} {clean}".strip() if buf else clean
            p_depth += clean.count("(") - clean.count(")")
            b_depth += clean.count("[") - clean.count("]")
            if p_depth <= 0 and b_depth <= 0 and not clean.endswith(","):
                merged.append(buf)
                buf = ""
                p_depth = b_depth = 0
        if buf:
            merged.append(buf)
        return merged

    @staticmethod
    def _split_top_level_args(args_str: str) -> List[str]:
        parts: List[str] = []
        cur: List[str] = []
        p_d = b_d = c_d = 0
        quote: Optional[str] = None
        for ch in args_str:
            if quote is not None:
                cur.append(ch)
                if ch == quote:
                    quote = None
                continue
            if ch in ("'", '"'):
                quote = ch
                cur.append(ch)
            elif ch == "(":
                p_d += 1
                cur.append(ch)
            elif ch == ")":
                p_d -= 1
                cur.append(ch)
            elif ch == "[":
                b_d += 1
                cur.append(ch)
            elif ch == "]":
                b_d -= 1
                cur.append(ch)
            elif ch == "{":
                c_d += 1
                cur.append(ch)
            elif ch == "}":
                c_d -= 1
                cur.append(ch)
            elif ch == "," and p_d == 0 and b_d == 0 and c_d == 0:
                parts.append("".join(cur).strip())
                cur.clear()
            else:
                cur.append(ch)
        tail = "".join(cur).strip()
        if tail:
            parts.append(tail)
        return parts

    @staticmethod
    def _infer_level(alias_name: str, proc_type: str, args: List[str]) -> str:
        joined = f"{alias_name} {proc_type} {' '.join(args)}".lower()
        if "l2" in joined:
            return "L2"
        if "finalize" in joined:
            return "FINALIZE"
        return "L1"

    def _compute_top_left_to_bottom_right_layout(self) -> None:
        if not self.nodes:
            return
        node_by_id = {n.node_id: n for n in self.nodes}
        order_index = {n.node_id: idx for idx, n in enumerate(self.nodes)}
        adj: Dict[str, List[str]] = {n.node_id: [] for n in self.nodes}
        preds: Dict[str, List[str]] = {n.node_id: [] for n in self.nodes}
        in_degree: Dict[str, int] = {n.node_id: 0 for n in self.nodes}
        valid_edges: List[Tuple[str, str]] = []

        for src, dst in self.edges:
            if src in node_by_id and dst in node_by_id and src != dst:
                adj[src].append(dst)
                preds[dst].append(src)
                in_degree[dst] += 1
                valid_edges.append((src, dst))

        self.edges = valid_edges
        depth: Dict[str, int] = {n.node_id: 0 for n in self.nodes}
        ready = sorted(
            [nid for nid, deg in in_degree.items() if deg == 0],
            key=lambda nid: order_index[nid],
        )
        visited: Set[str] = set()

        while ready:
            cur = ready.pop(0)
            visited.add(cur)
            for nxt in sorted(adj[cur], key=lambda nid: order_index[nid]):
                depth[nxt] = max(depth[nxt], depth[cur] + 1)
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    ready.append(nxt)
                    ready.sort(key=lambda nid: order_index[nid])

        for node in self.nodes:
            if node.node_id not in visited:
                depth[node.node_id] = max(depth.values(), default=0)

        columns: Dict[int, List[PipelineNodeData]] = {}
        for node in self.nodes:
            columns.setdefault(depth[node.node_id], []).append(node)

        row_pos_in_col: Dict[str, float] = {}
        for col_idx in sorted(columns.keys()):
            col_nodes = columns[col_idx]
            if col_idx == 0:
                col_nodes.sort(key=lambda n: order_index[n.node_id])
            else:

                def barycenter(n: PipelineNodeData) -> Tuple[float, int]:
                    p_list = [
                        row_pos_in_col[p] for p in preds[n.node_id] if p in row_pos_in_col
                    ]
                    return (
                        (sum(p_list) / len(p_list), order_index[n.node_id])
                        if p_list
                        else (float(order_index[n.node_id]), order_index[n.node_id])
                    )

                col_nodes.sort(key=barycenter)

            for r_idx, node in enumerate(col_nodes):
                row_pos_in_col[node.node_id] = float(r_idx)
                node.pos = (
                    150.0 + col_idx * 260.0,
                    110.0 + col_idx * 22.0 + r_idx * 88.0,
                )

    def get_downstream_nodes(self, start_node_id: str) -> List[PipelineNodeData]:
        node_by_id = {n.node_id: n for n in self.nodes}
        order_index = {n.node_id: idx for idx, n in enumerate(self.nodes)}
        if start_node_id not in node_by_id:
            return []
        adj: Dict[str, List[str]] = {n.node_id: [] for n in self.nodes}
        for src, dst in self.edges:
            if src in adj and dst in adj:
                adj[src].append(dst)
        reached = {start_node_id}
        queue = [start_node_id]
        while queue:
            cur = queue.pop(0)
            for nxt in adj.get(cur, []):
                if nxt not in reached:
                    reached.add(nxt)
                    queue.append(nxt)
        return sorted(
            [node_by_id[nid] for nid in reached], key=lambda n: order_index[n.node_id]
        )

    def step_back_and_clean_outputs(self, start_node_id: str) -> List[Path]:
        removed: List[Path] = []
        out_dirs = self.resolve_output_dirs()
        if not out_dirs:
            return removed
        affected = self.get_downstream_nodes(start_node_id)
        tokens: List[str] = []
        for node in affected:
            tokens.extend([node.alias.lower(), node.process.lower()])
            if node.level == "L2":
                tokens.append("_l2")
        for out_dir in out_dirs:
            if not out_dir.exists() or not out_dir.is_dir():
                continue
            for p in sorted(
                iter_files_safe(out_dir, max_files=2000, max_age_sec=2.0),
                key=lambda path: len(path.parts),
                reverse=True,
            ):
                if p == out_dir:
                    continue
                low_name = p.name.lower()
                try:
                    low_rel = str(p.relative_to(out_dir)).lower()
                except ValueError:
                    low_rel = low_name
                if p.is_file() and any(
                    tok and (tok in low_name or tok in low_rel) for tok in tokens
                ):
                    try:
                        p.unlink()
                        removed.append(p)
                    except OSError:
                        pass
        return removed

    def resolve_work_dirs(self) -> List[Path]:
        work_dirs: List[Path] = []
        base_dir = self.nf_path.parent
        default_work = base_dir / "work"
        if default_work.exists() and default_work.is_dir():
            work_dirs.append(default_work.resolve())

        if self.config_doc is not None:
            for key in ("workDir", "work_dir"):
                val = self.config_doc.params.get(key)
                if isinstance(val, str) and val.strip() and "${" not in val:
                    p = Path(val.strip().strip("'\""))
                    if not p.is_absolute():
                        p = (base_dir / p).resolve()
                    if p.exists() and p.is_dir() and p not in work_dirs:
                        work_dirs.append(p)
        return work_dirs

    def resolve_output_dirs(self) -> List[Path]:
        resolved_dirs: List[Path] = []
        if self.config_doc is None:
            return resolved_dirs
        for key in (
            "output_dir",
            "results_dir",
            "out_dir",
            "publish_dir",
            "l1_dir",
            "l2_dir",
        ):
            val = self.config_doc.params.get(key)
            if not isinstance(val, str) or not val.strip():
                continue
            for part in re.split(r"[,;]", val):
                cleaned = part.strip().strip("'\"")
                if not cleaned or "${" in cleaned:
                    continue
                p = Path(cleaned)
                if not p.is_absolute():
                    p = (self.nf_path.parent / p).resolve()
                if p not in resolved_dirs:
                    resolved_dirs.append(p)
        return resolved_dirs

    def resolve_output_dir(self) -> Optional[Path]:
        dirs = self.resolve_output_dirs()
        return dirs[0] if dirs else None

    def _map_node_to_work_dirs(
        self, node: PipelineNodeData, work_dirs: List[Path], nf_log_path: Path
    ) -> List[Path]:
        matched_wdirs: List[Path] = []
        tokens = [
            t.lower()
            for t in (node.alias, node.process, node.out_var or "")
            if t and len(t) >= 2
        ]

        if nf_log_path.exists() and nf_log_path.is_file():
            try:
                log_lines = nf_log_path.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                for line in log_lines[-2000:]:
                    low_line = line.lower()
                    if any(tok in low_line for tok in tokens):
                        for m in self.WORK_TASK_RE.finditer(line):
                            rel_hash = m.group(1)
                            for wroot in work_dirs:
                                cand = (wroot / rel_hash).resolve()
                                if cand.exists() and cand.is_dir() and cand not in matched_wdirs:
                                    matched_wdirs.append(cand)
            except OSError:
                pass

        if matched_wdirs:
            return matched_wdirs

        checked = 0
        for wroot in work_dirs:
            try:
                for p1 in sorted(wroot.iterdir()):
                    if not p1.is_dir() or p1.name.startswith("."):
                        continue
                    for task_dir in sorted(p1.iterdir(), reverse=True):
                        if not task_dir.is_dir() or task_dir.name.startswith("."):
                            continue
                        checked += 1
                        if checked > 250:
                            return matched_wdirs
                        cmd_file = task_dir / ".command.sh"
                        if cmd_file.exists() and cmd_file.is_file():
                            try:
                                cmd_txt = cmd_file.read_text(
                                    encoding="utf-8", errors="replace"
                                ).lower()
                                if any(tok in cmd_txt for tok in tokens):
                                    res_td = task_dir.resolve()
                                    if res_td not in matched_wdirs:
                                        matched_wdirs.append(res_td)
                            except OSError:
                                pass
            except OSError:
                pass

        return matched_wdirs

    def _is_relevant_io_file(self, file_path: Path) -> bool:
        if not file_path.is_file():
            return False
        if file_path.name in self.NON_IO_FILENAMES:
            return False
        if file_path.suffix.lower() == ".py":
            return False
        return True

    def scan_results_and_logs(self) -> None:
        collected_logs: List[Path] = []

        def add_log(path: Path) -> None:
            resolved = self._safe_resolve(path)
            if (
                resolved is not None
                and resolved.exists()
                and resolved.is_file()
                and resolved.suffix.lower() == ".log"
                and resolved not in collected_logs
            ):
                collected_logs.append(resolved)

        base_dir = self.nf_path.parent
        nf_log_path = base_dir / ".nextflow.log"
        add_log(nf_log_path)
        for p in sorted(base_dir.glob("*.log")):
            add_log(p)
        for sub_name in ("logs", "log"):
            sub_dir = base_dir / sub_name
            if sub_dir.exists() and sub_dir.is_dir():
                for p in sorted(
                    iter_files_safe(sub_dir, suffixes={".log"}, max_files=200, max_age_sec=3.0)
                ):
                    add_log(p)

        out_dirs = self.resolve_output_dirs()
        work_dirs = self.resolve_work_dirs()

        output_artifacts: List[Path] = []
        for out_path in out_dirs:
            if out_path.exists() and out_path.is_dir():
                for log_p in sorted(
                    iter_files_safe(out_path, suffixes={".log"}, max_files=300, max_age_sec=3.0)
                ):
                    add_log(log_p)
                for art in iter_files_safe(out_path, max_files=1200, max_age_sec=3.0):
                    if self._is_relevant_io_file(art) and art not in output_artifacts:
                        output_artifacts.append(art)

        root_and_work_files: List[Path] = []
        for root_f in iter_files_safe(base_dir, max_files=600, max_age_sec=3.0):
            if self._is_relevant_io_file(root_f) and root_f not in root_and_work_files:
                root_and_work_files.append(root_f)
        for wdir in work_dirs:
            for wf in iter_files_safe(wdir, max_files=1500, max_age_sec=3.0):
                if self._is_relevant_io_file(wf) and wf not in root_and_work_files:
                    root_and_work_files.append(wf)

        preds_by_node: Dict[str, List[str]] = {n.node_id: [] for n in self.nodes}
        for src, dst in self.edges:
            preds_by_node.setdefault(dst, []).append(src)
        node_by_id = {n.node_id: n for n in self.nodes}

        for node in self.nodes:
            tokens = [
                t.lower()
                for t in (node.alias, node.process, node.out_var or "")
                if t and len(t) >= 2
            ]
            if node.level == "L2":
                tokens.append("_l2")

            node_wdirs = self._map_node_to_work_dirs(node, work_dirs, nf_log_path)

            out_matches: List[Path] = []
            for art in output_artifacts:
                low_art = f"{art.name.lower()} {str(art.parent).lower()}"
                if any(tok in low_art for tok in tokens) and art not in out_matches:
                    out_matches.append(art)
            for nwdir in node_wdirs:
                for wf in iter_files_safe(nwdir, max_files=250, max_age_sec=3.0):
                    if self._is_relevant_io_file(wf) and wf not in out_matches:
                        out_matches.append(wf)
            if not out_matches:
                for rf in root_and_work_files:
                    low_rf = f"{rf.name.lower()} {str(rf.parent).lower()}"
                    if any(tok in low_rf for tok in tokens) and rf not in out_matches:
                        out_matches.append(rf)
            node.matched_files = sorted(out_matches)[:35]

            in_matches: List[Path] = [
                p for p in node.input_files if self._is_relevant_io_file(p)
            ]
            pred_tokens: List[str] = []
            for pid in preds_by_node.get(node.node_id, []):
                pnode = node_by_id.get(pid)
                if pnode is not None:
                    pred_tokens.extend(
                        [t.lower() for t in (pnode.alias, pnode.process, pnode.out_var or "") if t]
                    )
                    for pmf in pnode.matched_files:
                        if self._is_relevant_io_file(pmf) and pmf not in in_matches:
                            in_matches.append(pmf)

            all_search_tokens = tokens + pred_tokens
            for rf in root_and_work_files:
                low_rf = f"{rf.name.lower()} {str(rf.parent).lower()}"
                if (
                    any(tok in low_rf for tok in all_search_tokens)
                    and rf not in node.matched_files
                    and rf not in in_matches
                ):
                    in_matches.append(rf)

            for nwdir in node_wdirs:
                for wf in iter_files_safe(nwdir, max_files=250, max_age_sec=3.0):
                    if (
                        self._is_relevant_io_file(wf)
                        and wf not in node.matched_files
                        and wf not in in_matches
                    ):
                        in_matches.append(wf)

            node.input_files = in_matches[:35]

        self.log_files = collected_logs
        self.validate_pipeline()

    def collect_node_probe_summary(self, node: PipelineNodeData) -> List[str]:
        tokens = [
            t.lower()
            for t in (node.alias, node.process, node.node_kind, node.out_var or "")
            if t
        ]
        probe_lines: List[str] = []
        for log_p in self.log_files:
            try:
                for raw_line in log_p.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines():
                    if any(tok in raw_line.lower() for tok in tokens):
                        probe_lines.append(raw_line.strip())
                        if len(probe_lines) >= 12:
                            return probe_lines
            except OSError:
                continue
        return probe_lines