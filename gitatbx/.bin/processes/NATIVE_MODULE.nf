nextflow.enable.dsl=2

process NATIVE_MODULE {
    input:
        val env_exe          
        val script           
        path(input_parquet)  
        val plot_type        
        val level_tag        
        val extraParams      

    output:
        path("*.parquet"), emit: signal

    script:
        def parserFile = moduleDir.resolve('../lib/argsParser.groovy').toFile()
        def namingUtilsFile = moduleDir.resolve('../lib/SignalNamingUtils.groovy').toFile()
        
        if (!parserFile.exists()) {
            throw new java.io.FileNotFoundException("[NATIVE_MODULE] CRITICAL: 'argsParser.groovy' missing.")
        }
        if (!namingUtilsFile.exists()) {
            throw new java.io.FileNotFoundException("[NATIVE_MODULE] CRITICAL: 'SignalNamingUtils.groovy' missing.")
        }
        
        Class ArgsParser = new GroovyClassLoader(Thread.currentThread().getContextClassLoader()).parseClass(parserFile)
        Class SNU = new GroovyClassLoader(Thread.currentThread().getContextClassLoader()).parseClass(namingUtilsFile)

        if (env_exe == null || env_exe.toString().trim().isEmpty()) {
            throw new IllegalArgumentException("[NATIVE_MODULE] CRITICAL: 'env_exe' parameter is NULL or EMPTY.")
        }
        def activeEnvExe = env_exe.toString().trim()

        if (script == null || script.toString().trim().isEmpty()) {
            throw new IllegalArgumentException("[NATIVE_MODULE] CRITICAL: 'script' parameter is NULL or EMPTY.")
        }
        def cleanScript = script.toString().trim().replaceAll(/^["']|["']$/, '')

        def targetScriptFile = new java.io.File(cleanScript)
        if (!targetScriptFile.isAbsolute()) {
            targetScriptFile = workflow.projectDir.resolve(cleanScript).toFile()
        }

        if (!targetScriptFile.exists()) {
            throw new java.io.FileNotFoundException("[NATIVE_MODULE] CRITICAL: Target script file missing at '${targetScriptFile.absolutePath}'")
        }

        if (level_tag == null || level_tag.toString().trim().isEmpty()) {
            throw new IllegalArgumentException("[NATIVE_MODULE] CRITICAL: 'level_tag' parameter is mandatory (must be 'L1' or 'L2').")
        }
        def level = level_tag.toString().trim().toUpperCase()
        if (level != 'L1' && level != 'L2') {
            throw new IllegalArgumentException("[NATIVE_MODULE] CRITICAL: Invalid level_tag '${level}'. Must be 'L1' or 'L2'.")
        }

        def scriptName         = targetScriptFile.name
        def resolvedScriptPath = targetScriptFile.absolutePath

        def parsedParams = ArgsParser.parse(extraParams)
        def rawArgs      = parsedParams.extraArgsStr ?: ""
        
        def extraArgsString = rawArgs
            .replace('\\', '')
            .replaceAll(/''+/, "'")
            .replaceAll(/""+/, '"')
            .replaceAll(/\[\s*(.*?)\s*\]/) { String _fullMatch, String inner ->
                inner.replaceAll(/['"]/, "").split(',').collect { String item -> item.trim() }.join(',')
            }
            .trim()

        def isL2          = (level == 'L2')
        
        // Robust extraction of the primary single input file path for atomic scripts
        def primaryInput  = (input_parquet instanceof List || input_parquet.getClass().isArray()) ? input_parquet[0] : input_parquet
        def inputFileName = primaryInput instanceof java.nio.file.Path ? primaryInput.getFileName().toString() : new java.io.File(input_parquet.toString()).name
        def rawStem       = inputFileName.replaceAll(/\.[^.]+$/, '')
        
        def contextFolderName = ""
        def logBaseName       = ""
        def filePrefix        = ""

        if (isL2) {
            def l2FolderVal   = params.l2_folder ? params.l2_folder.toString().trim() : "${params.project_name}_l2"
            contextFolderName = l2FolderVal
            logBaseName       = "${params.project_name}_l2.log"
            filePrefix        = params.project_name.toString().trim()
        } else {
            def prefixMatcher = rawStem =~ /^([a-zA-Z0-9]+_[0-9]+)/
            if (!prefixMatcher.find()) {
                throw new IllegalArgumentException("[NATIVE_MODULE] CRITICAL: L1 input file '${inputFileName}' does not conform to expected prefix pattern ('<PROJECT>_<ID>').")
            }
            filePrefix        = prefixMatcher.group(1)
            contextFolderName = "${params.project_name}_l1/${filePrefix}"
            logBaseName       = "${filePrefix}.log"
        }

        def contextDirPath = new java.io.File("${workflow.launchDir}/${params.output_dir}/${contextFolderName}/.bin").getCanonicalPath()
        def textLogPath    = "${contextDirPath}/${logBaseName}"

        def targetFilename = SNU.getTargetFilenameFromTask(filePrefix, task.process, "parquet")
        def processAlias   = task.process ? task.process.tokenize(':').last() : "NATIVE_MODULE"

        // Ensure atomic scripts receive exactly ONE primary input file argument
        def inputFilesArg = primaryInput.toString()

        """
        #!/bin/bash
        set -e -o pipefail

        CONTEXT_DIR="${contextDirPath}"
        TXT_LOG="${textLogPath}"
        LOCK_FILE="\${TXT_LOG}.lock"
        MOD_TAG="${processAlias}"
        LEVEL_TAG="${level}"
        EXEC_BIN="${activeEnvExe}"
        TARGET_FILENAME="${targetFilename}"

        mkdir -p "\$CONTEXT_DIR"

        log_entry() {
            local state="\$1"
            local message="\$2"
            (
                flock -x 200
                printf "[%s] [%s] [%s] [NATIVE_MODULE] [%s] %s\\n" \
                    "\$(date '+%Y-%m-%d %H:%M:%S.%3N')" \
                    "\$LEVEL_TAG" \
                    "\$state" \
                    "\$MOD_TAG" \
                    "\$message" >> "\$TXT_LOG"
            ) 200>>"\$LOCK_FILE"
        }

        if [ ! -f "\$EXEC_BIN" ]; then
            log_entry "ERROR" "Python executable missing: '\$EXEC_BIN'"
            echo "FATAL: [NATIVE_MODULE] Binary path '\$EXEC_BIN' does not exist." >&2
            exit 1
        fi

        if [ ! -x "\$EXEC_BIN" ]; then
            log_entry "ERROR" "Python binary lacks execution permissions: '\$EXEC_BIN'"
            echo "FATAL: [NATIVE_MODULE] Binary '\$EXEC_BIN' is not executable." >&2
            exit 1
        fi

        log_entry "INFO" "Executing: \${EXEC_BIN} ${resolvedScriptPath} ${inputFilesArg} ${extraArgsString}"

        TEMP_STDERR=\$(mktemp)
        TEMP_STDOUT=\$(mktemp)

        set +e
        PYTHONUNBUFFERED=1 "\${EXEC_BIN}" "${resolvedScriptPath}" ${inputFilesArg} ${extraArgsString} >"\$TEMP_STDOUT" 2>"\$TEMP_STDERR"
        EXIT_CODE=\$?
        set -e

        TS=\$(date '+%Y-%m-%d %H:%M:%S.%3N')

        if [ -s "\$TEMP_STDOUT" ]; then
            (
                flock -x 200
                awk -v ts="\$TS" -v lvl="\$LEVEL_TAG" -v mod="\$MOD_TAG" \
                    '{ sub(/^\\[[A-Za-z0-9_]+\\][ \\t]*(INFO|ERROR)?:[ \\t]*/, ""); print "[" ts "] [" lvl "] [INFO] [NATIVE_MODULE] [" mod "] " \$0 }' "\$TEMP_STDOUT" >> "\$TXT_LOG"
            ) 200>>"\$LOCK_FILE"
        fi

        if [ -s "\$TEMP_STDERR" ]; then
            (
                flock -x 200
                awk -v ts="\$TS" -v lvl="\$LEVEL_TAG" -v mod="\$MOD_TAG" \
                    '{ sub(/^\\[[A-Za-z0-9_]+\\][ \\t]*(INFO|ERROR)?:[ \\t]*/, ""); print "[" ts "] [" lvl "] [ERROR] [NATIVE_MODULE] [" mod "] " \$0 }' "\$TEMP_STDERR" >> "\$TXT_LOG"
            ) 200>>"\$LOCK_FILE"
        fi

        if [ \$EXIT_CODE -ne 0 ]; then
            log_entry "ERROR" "Script returned error code \$EXIT_CODE."
            echo "FATAL: [NATIVE_MODULE] Execution failed in script '${scriptName}'" >&2
            cat "\$TEMP_STDERR" >&2
            rm -f "\$TEMP_STDOUT" "\$TEMP_STDERR"
            exit \$EXIT_CODE
        fi

        GENERATED_FILE=\$(tail -n 1 "\$TEMP_STDOUT" | tr -d '\\r\\n')
        rm -f "\$TEMP_STDOUT" "\$TEMP_STDERR"

        if [ -z "\$GENERATED_FILE" ] || [ ! -f "\$GENERATED_FILE" ]; then
            log_entry "ERROR" "Module exited 0 but produced no valid output path. Output string: '\$GENERATED_FILE'"
            echo "FATAL: [NATIVE_MODULE] '${scriptName}' failed to generate valid Parquet output: '\$GENERATED_FILE'" >&2
            exit 1
        fi

        PLOT_TYPE_VAL="${plot_type ?: ''}"
        "\$EXEC_BIN" -c "
import duckdb
conn = duckdb.connect()
conn.execute('''
    COPY (SELECT * FROM read_parquet('\$GENERATED_FILE')) 
    TO './\$TARGET_FILENAME' 
    (FORMAT PARQUET, COMPRESSION 'ZSTD', KV_METADATA {'plot_type': '${plot_type ?: ''}'})
''')
"

        # 1. Saubere Zieldatei ins .bin-Verzeichnis kopieren
        cp "./\$TARGET_FILENAME" "\$CONTEXT_DIR/\$TARGET_FILENAME"
        log_entry "INFO" "Procedure output stored and published as pipeline-driven file: \$CONTEXT_DIR/\$TARGET_FILENAME"

        # 2. Summary-Dateien umbenennen und ins .bin-Verzeichnis kopieren
        NEW_SUMMARY_NAME="\$(basename "\$TARGET_FILENAME" .parquet)_summary.parquet"
        for summary_file in *_summary.parquet; do
            if [ -s "\$summary_file" ]; then
                mv "\$summary_file" "\$NEW_SUMMARY_NAME"
                cp "\$NEW_SUMMARY_NAME" "\$CONTEXT_DIR/\$NEW_SUMMARY_NAME"
                log_entry "INFO" "Renamed and moved summary file into .bin: \$CONTEXT_DIR/\$NEW_SUMMARY_NAME"
            fi
        done

        # 3. ULTIMATIVE BEREINIGUNG: Lösche im WorkDir alles außer dem finalen Ziel und dem Summary,
        # damit Nextflow NIEMALS kanonische Dateien emittiert oder in Root-Ordner publiziert!
        find . -maxdepth 1 -name "*.parquet" ! -name "\$TARGET_FILENAME" ! -name "\$NEW_SUMMARY_NAME" -delete
        """
}