# VM vs. Container vs. Environment — Entscheidung für ATBX

## Kurzantwort

**Keine VM erzeugen.** Für ATBX ist die richtige Kombination:

1. **Lokal ohne Virtualisierung** als Default (schnellster Weg, Nextflow `local` Executor).
2. **Container (Docker/Podman auf Windows/macOS, Apptainer auf Linux/HPC)** als
   reproduzierbare Umgebung, per Nextflow-Profil zuschaltbar.
3. **conda/mamba-`environment.yml`** als leichtgewichtige Alternative ohne Container-Runtime.

## Warum keine VM?

- Eine VM virtualisiert die ganze Maschine (eigenes OS, eigener Kernel). Auf
  Windows/macOS läuft sie zusätzlich über Hyper-V/Hypervisor — CPU-Overhead ist
  mit Hardware-Virtualisierung zwar klein (wenige Prozent), aber:
- **I/O ist der eigentliche Engpass**, nicht CPU. EEG/ECG/EDA-Pipelines bewegen
  große Dateien (FIF/Parquet/XDF) zwischen Tasks. In einer VM liegen Daten
  entweder im VM-Image (langsam, schwer zu sichern) oder in Shared Folders
  (9p/VirtioFS/SMB), die bei vielen kleinen Dateien und Metadaten-Operationen
  deutlich langsamer sind als natives Dateisystem. Nextflow-Workdirs erzeugen
  sehr viele Dateien — genau das schmerzt in Shared Folders.
- RAM/CPU müssen vorab partitioniert werden; die Analyse konkurriert dann mit
  dem Host, statt dynamisch alle Kerne zu nutzen.
- GPU-Passthrough ist in VMs kompliziert bis unmöglich; im Container ist es
  ein Flag (`--gpus all` / Apptainer `--nv`).
- Eine VM ist ein schweres Artefakt (GBs), schlecht versionierbar, schlecht in
  CI testbar. Ein Container-Image ist deklarativ (Dockerfile), cachebar und
  in CI baubar.

## Wo entsteht Overhead wirklich?

| Schicht | CPU | I/O / Dateisystem | Startzeit |
|---|---|---|---|
| Nativ (local) | 0 % | 0 % | 0 |
| Container (Linux nativ) | ~0 % | ~0 % bei Bind-Mounts | < 1 s pro Task |
| Container auf Win/macOS (Docker Desktop) | gering | spürbar bei vielen kleinen Dateien (VM-Dateisystem dahinter) | ~1 s |
| VM | wenige % | deutlich (Shared Folders) bzw. Image-I/O | Minuten |

Wichtig: Docker Desktop auf Windows/macOS nutzt intern selbst eine Linux-VM.
Der I/O-Nachteil kommt also nicht vom Container-Konzept, sondern vom
Dateisystem-Übergang. Gegenmittel: Daten und Nextflow-Workdir **innerhalb**
des Linux-Dateisystems halten (WSL2-Dateisystem statt `/mnt/c`, auf macOS
VirtioFS), nicht auf dem Windows-Laufwerk.

Für ATBX konkret ist der größte vermeidbare Overhead aktuell nicht
Virtualisierung, sondern `stageInMode/stageOutMode = 'copy'` in
`gitatbx/.bin/nextflow.config`: Jede Datei wird pro Task kopiert statt
verlinkt. Auf nativem Linux/macOS ist `symlink` praktisch kostenlos.
`copy` nur dort, wo Symlinks nicht funktionieren (manche NFS/Windows-Setups) —
dafür gibt es jetzt das Profil `copy_stage`.

## Empfehlung pro OS

- **Linux (Labor-PC, Server, HPC):** nativ oder Apptainer. Apptainer braucht
  keine Root-Rechte, läuft auf HPC-Clustern und hat praktisch keinen Overhead.
- **Windows:** WSL2 + darin nativ oder Docker/Podman. Daten ins WSL-Dateisystem
  legen, nicht nach `C:\`. Nextflow läuft in WSL2 nativ schnell.
- **macOS:** nativ (conda/mamba) für Geschwindigkeit; Docker nur für
  Reproduzierbarkeit, Daten per VirtioFS.

## Reproduzierbarkeit ohne Geschwindigkeitsverlust

- Nextflow `-resume` (Cache) bleibt der größte Speed-Hebel: unveränderte Tasks
  werden nicht neu gerechnet — unabhängig von VM/Container.
- Container-Image mit gepinnten Versionen (`container/Dockerfile`) für
  Publikationen; lokal darf weiter nativ gerechnet werden, solange die
  Environment (`environment.yml`) dieselben Versionen pinnt.
- Executor-Ressourcen nicht hartkodieren (bisher 16 CPUs / 31 GB): Profile in
  `gitatbx/.bin/conf/profiles.config` erkennen die Maschine bzw. lassen sich
  per `-profile` wählen.

## Nutzung

```bash
nextflow run <pipeline>.nf -profile local      # nativ, schnellster Weg
nextflow run <pipeline>.nf -profile docker     # reproduzierbar
nextflow run <pipeline>.nf -profile apptainer  # Linux/HPC
nextflow run <pipeline>.nf -resume             # Cache nutzen
```
