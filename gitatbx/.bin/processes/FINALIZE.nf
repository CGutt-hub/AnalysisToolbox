nextflow.enable.dsl=2

process FINALIZE {

    input:
        val master_signals
        val copy_signals
        val sync_triggers
        val level

    output:
        val finalized_path_val, emit: signal

    exec:
        def gcl = new GroovyClassLoader(Thread.currentThread().contextClassLoader)

        def fuFile = [
            moduleDir.resolve('../lib/FinalizationUtils.groovy').toFile(),
            moduleDir.resolve('../../lib/FinalizationUtils.groovy').toFile()
        ].find { java.io.File candidateFile -> candidateFile && candidateFile.exists() }

        def baseGitFile = [
            moduleDir.resolve('../lib/base/BaseGitUtils.groovy').toFile(),
            moduleDir.resolve('../../lib/base/BaseGitUtils.groovy').toFile()
        ].find { java.io.File candidateFile -> candidateFile && candidateFile.exists() }

        def baseFsFile = [
            moduleDir.resolve('../lib/base/BaseFileSystemUtils.groovy').toFile(),
            moduleDir.resolve('../../lib/base/BaseFileSystemUtils.groovy').toFile()
        ].find { java.io.File candidateFile -> candidateFile && candidateFile.exists() }

        if (!fuFile || !baseGitFile || !baseFsFile) {
            throw new java.io.FileNotFoundException("[FINALIZE] CRITICAL: Required utility classes missing from classpath.")
        }

        gcl.addClasspath(fuFile.parentFile.absolutePath)
        def FU                  = gcl.parseClass(fuFile)
        def BaseGitUtils        = gcl.parseClass(baseGitFile)
        def BaseFileSystemUtils = gcl.parseClass(baseFsFile)

        def lvlUpper   = level.toString().trim().toUpperCase()
        def processTag = "FINALIZE_${lvlUpper}"
        def lvl        = lvlUpper

        def outputDirVal   = params.output_dir.toString().trim()
        def projectNameVal = params.project_name.toString().trim()
        def launchDir      = workflow.launchDir.toFile()

        def targetRelPath  = ""
        def pidStr         = ""
        def logFileName    = ""

        if (lvlUpper == "L1") {
            def flatMaster = master_signals instanceof List ? master_signals.flatten() : [master_signals]
            def firstMaster = flatMaster[0]
            if (firstMaster instanceof List || firstMaster.getClass().isArray()) {
                firstMaster = firstMaster[-1]
            }
            def samplePath = firstMaster.toString()
            def sampleName = new java.io.File(samplePath).name

            def prefix     = "${projectNameVal}_"
            if (!sampleName.startsWith(prefix)) {
                throw new IllegalArgumentException("[${processTag}] CRITICAL: Input file '${sampleName}' violates strict naming convention.")
            }
            pidStr = prefix + sampleName.substring(prefix.length()).split("[_\\.-]")[0]

            targetRelPath = "${outputDirVal}/${projectNameVal}_l1/${pidStr}"
            logFileName   = "${pidStr}.log"
        } else if (lvlUpper == "L2") {
            pidStr        = "L2 Cohort"
            targetRelPath = "${outputDirVal}/${projectNameVal}_l2"
            logFileName   = "${projectNameVal}_l2.log"
        } else {
            throw new IllegalArgumentException("[${processTag}] Invalid level parameter provided: '${level}'.")
        }

        def targetRootDir = new java.io.File(launchDir, targetRelPath)
        def binDir        = new java.io.File(targetRootDir, ".bin")
        if (!binDir.exists() && !binDir.mkdirs()) {
            throw new IllegalStateException("[${processTag}] Failed to create directory structure: ${binDir.absolutePath}")
        }

        File targetLogFile = new java.io.File(binDir, logFileName)

        File globalBinDir  = new java.io.File(targetRootDir, "../../.bin")
        if (!globalBinDir.exists()) {
            globalBinDir.mkdirs()
        }
        File globalLog     = new java.io.File(globalBinDir, "${projectNameVal}.log")

        if (lvlUpper == "L1") {
            BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] Derived participant ID '${pidStr}' directly from input path.")
            BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] === Participant ${pidStr} Finalization Initialized ===")
        } else {
            BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] Probe succeeded: cohort target directory initialized.")
            BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] === Cohort L2 Finalization Initialized ===")
        }

        BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] Step 1/2: Probing input signals validation...")

        def safeMaster = master_signals instanceof List ? master_signals.flatten() : [master_signals]
        def safeCopy   = (copy_signals instanceof List ? copy_signals.flatten() : (copy_signals ? [copy_signals] : [])).findAll { item -> item != null }
        def safeSync   = sync_triggers instanceof List ? sync_triggers.flatten() : (sync_triggers ? [sync_triggers] : [])

        def cleanMaster = FU.validateSignals(safeMaster, 12L)
        def cleanCopy   = safeCopy.isEmpty() ? [] : FU.validateSignals(safeCopy, 12L)
        def cleanSync   = lvlUpper == "L2" ? [] : FU.validateSignals(safeSync, 12L)

        if (cleanMaster.isEmpty() || (lvlUpper == "L1" && cleanSync.isEmpty()) || (!safeCopy.isEmpty() && cleanCopy.size() < safeCopy.size())) {
            BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [ERROR] [${processTag}] [FINALIZATION] Step 1/2 Failed: Validation probe reported missing master, copy, or sync trigger files.")
            throw new IllegalStateException("[${processTag}] Step 1 Failed: Signal validation probe failed for ${pidStr}.")
        }

        // Kopiert Master- und Copy-Signale ins Root des Zielordners, damit L2 sie generisch per Suffix findet
        def publishedNames = new java.util.HashSet()
        cleanMaster.each { masterFilePath ->
            def srcFile = new java.io.File(masterFilePath.toString())
            if (srcFile.exists()) {
                def destFile = new java.io.File(targetRootDir, srcFile.name)
                java.nio.file.Files.copy(srcFile.toPath(), destFile.toPath(), java.nio.file.StandardCopyOption.REPLACE_EXISTING)
                publishedNames.add(srcFile.name)
                BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] Published master file to root: ${destFile.name}")
            }
        }

        def matchingCopy = (lvlUpper == "L1")
            ? cleanCopy.findAll { copyFilePath ->
                def fn = new java.io.File(copyFilePath.toString()).name
                fn.startsWith("${pidStr}_") || fn.startsWith("${pidStr}.") || fn.startsWith("${pidStr}-")
            }
            : cleanCopy

        matchingCopy.each { copyFilePath ->
            def srcFile = new java.io.File(copyFilePath.toString())
            if (srcFile.exists() && !publishedNames.contains(srcFile.name)) {
                def destFile = new java.io.File(targetRootDir, srcFile.name)
                java.nio.file.Files.copy(srcFile.toPath(), destFile.toPath(), java.nio.file.StandardCopyOption.REPLACE_EXISTING)
                publishedNames.add(srcFile.name)
                BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] Published copy signal to root: ${destFile.name}")
            }
        }

        BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] Step 1/2 Complete: Validation probe succeeded (${cleanMaster.size()} master, ${matchingCopy.size()} copy validated).")

        if (FU.removeLockFile(binDir)) {
            BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] Gracefully removed log lock file for ${pidStr}")
        }

        // STEP 2: Git Sync Execution mit Timeout & globalem Logging
        BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] Step 2/2: Handing off to Git auto-sync operation...")
        if (lvlUpper == "L1") {
            BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] === Participant ${pidStr} Finalization Complete ===")
        } else {
            BaseFileSystemUtils.appendLog(targetLogFile, "[${lvl}] [INFO] [${processTag}] [FINALIZATION] === Cohort L2 Finalization Complete ===")
        }

        def gitRoot = FU.findGitRoot(BaseGitUtils, launchDir)
        if (gitRoot != null) {
            def commitMsg = (lvlUpper == "L1") ?
                            "autosync: finalize participant ${pidStr} L1 outputs" :
                            "autosync: finalize cohort ${projectNameVal} L2 outputs"

            try {
                def executor = java.util.concurrent.Executors.newSingleThreadExecutor()
                def future = executor.submit({
                    return FU.executeGitSync(BaseGitUtils, gitRoot, targetRelPath, commitMsg)
                } as java.util.concurrent.Callable)

                def gitRes = future.get(5, java.util.concurrent.TimeUnit.SECONDS)
                executor.shutdownNow()

                if (gitRes.success) {
                    BaseFileSystemUtils.appendLog(globalLog, "[${lvl}] [INFO] [${processTag}] Git sync completed for ${pidStr}")
                } else {
                    BaseFileSystemUtils.appendLog(globalLog, "[${lvl}] [WARN] [${processTag}] Git sync failed for ${pidStr} (Non-fatal): ${gitRes.error}")
                }
            } catch (Throwable e) {
                BaseFileSystemUtils.appendLog(globalLog, "[${lvl}] [WARN] [${processTag}] Git sync timed out or failed for ${pidStr} (Non-fatal): ${e.message}")
            }
        } else {
            BaseFileSystemUtils.appendLog(globalLog, "[${lvl}] [INFO] [${processTag}] Git repository root not found. Skipping optional git auto-sync for ${pidStr}")
        }

        finalized_path_val = (lvlUpper == "L1") ? "${outputDirVal}/${projectNameVal}_l1" : true
}