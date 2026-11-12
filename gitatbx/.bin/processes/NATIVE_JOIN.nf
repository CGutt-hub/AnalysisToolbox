nextflow.enable.dsl=2

process NATIVE_JOIN {

    publishDir (
        path: {
            def isL2 = (level_tag ? level_tag.toString().trim().toUpperCase() : "L1") == "L2"
            def l2FolderVal = params.l2_folder ? params.l2_folder.toString().trim() : "${params.project_name}_l2"
            return isL2 ? 
                "${params.output_dir}/${l2FolderVal}/.bin" : 
                "${params.output_dir}/${params.project_name}_l1/${participant_id}/.bin"
        },
        mode: 'copy',
        pattern: "*.parquet"
    )

    input:
        val parquet_files
        val join_tag         // Explicit signal name passed from workflow
        val level_tag
        val key_column
        val scale_tag

    output:
        path("*.parquet"), emit: signal

    exec:
        def gcl = new GroovyClassLoader(Thread.currentThread().contextClassLoader)
        
        def managerFile = [
            moduleDir.resolve('../lib/TableManager.groovy').toFile(),
            moduleDir.resolve('../../lib/TableManager.groovy').toFile()
        ].find { java.io.File candidateFile -> candidateFile && candidateFile.exists() }

        def baseFsFile = [
            moduleDir.resolve('../lib/base/BaseFileSystemUtils.groovy').toFile(),
            moduleDir.resolve('../../lib/base/BaseFileSystemUtils.groovy').toFile()
        ].find { java.io.File candidateFile -> candidateFile && candidateFile.exists() }

        def namingUtilsFile = [
            moduleDir.resolve('../lib/SignalNamingUtils.groovy').toFile(),
            moduleDir.resolve('../../lib/SignalNamingUtils.groovy').toFile()
        ].find { java.io.File candidateFile -> candidateFile && candidateFile.exists() }

        if (!managerFile || !baseFsFile || !namingUtilsFile) {
            throw new java.io.FileNotFoundException("[NATIVE_JOIN] CRITICAL: Required utility classes missing from classpath.")
        }

        gcl.addClasspath(managerFile.parentFile.absolutePath)
        def TM                  = gcl.parseClass(managerFile)
        def BaseFileSystemUtils = gcl.parseClass(baseFsFile)
        def SNU                 = gcl.parseClass(namingUtilsFile)

        def outputDirVal   = params.output_dir.toString().trim()
        def projectNameVal = params.project_name.toString().trim()
        def l2FolderVal    = params.l2_folder ? params.l2_folder.toString().trim() : "${params.project_name}_l2"
        def launchDir      = workflow.launchDir.toFile()
        
        def lvl            = level_tag ? level_tag.toString().trim().toUpperCase() : "L1"
        def isL2           = (lvl == "L2")
        def signalName     = join_tag ? join_tag.toString().trim() : "join_output"
        def keyStr         = key_column ? key_column.toString().trim() : "time"
        def scaleStr       = scale_tag  ? scale_tag.toString().trim().toLowerCase() : "continuous"

        def derivedId  = isL2 ? projectNameVal : TM.deriveIdentifier(parquet_files)
        participant_id = derivedId ?: "UNKNOWN_IDENTIFIER"

        def contextFolderName = isL2 ? l2FolderVal : "${projectNameVal}_l1/${participant_id}"
        def logFileName       = isL2 ? "${projectNameVal}_l2.log" : "${participant_id}.log"

        def realLogDir = new java.io.File(launchDir, "${outputDirVal}/${contextFolderName}/.bin")
        if (!realLogDir.exists()) realLogDir.mkdirs()
        File mainLog = new java.io.File(realLogDir, logFileName)

        if (!isL2 && derivedId == null) {
            BaseFileSystemUtils.appendLog(mainLog, "[${lvl}] [ERROR] [NATIVE_JOIN] [${signalName}] Probe failed: unable to derive participant identifier.")
            throw new IllegalStateException("[NATIVE_JOIN] Probe failed: Identifier derivation failed.")
        }

        BaseFileSystemUtils.appendLog(mainLog, "[${lvl}] [INFO] [NATIVE_JOIN] [${signalName}] Probe succeeded: target ID '${participant_id}'.")
        BaseFileSystemUtils.appendLog(mainLog, "[${lvl}] [INFO] [NATIVE_JOIN] [${signalName}] === Target ${participant_id} Join Initialized (${lvl}) ===")

        BaseFileSystemUtils.appendLog(mainLog, "[${lvl}] [INFO] [NATIVE_JOIN] [${signalName}] Step 1/2: Probing input signals validation...")
        
        List<String> cleanFiles = TM.validateInputs(parquet_files)
        if (cleanFiles != null && !cleanFiles.isEmpty()) {
            BaseFileSystemUtils.appendLog(mainLog, "[${lvl}] [INFO] [NATIVE_JOIN] [${signalName}] Step 1/2 Complete: Validation probe succeeded (${cleanFiles.size()} files validated).")
        } else {
            BaseFileSystemUtils.appendLog(mainLog, "[${lvl}] [ERROR] [NATIVE_JOIN] [${signalName}] Step 1/2 Failed: Validation probe reported invalid or missing inputs.")
            throw new IllegalStateException("[NATIVE_JOIN] Step 1 Failed: Input validation probe failed.")
        }

        def targetFilename = isL2 ? SNU.getTargetFilename(projectNameVal, signalName, "parquet") : SNU.getTargetFilename(participant_id, signalName, "parquet")
        def localDest      = new java.io.File(task.workDir.toFile(), targetFilename)

        String execError = TM.executeJoin(cleanFiles, localDest.absolutePath, keyStr, scaleStr)
        if (execError == null) {
            BaseFileSystemUtils.appendLog(mainLog, "[${lvl}] [INFO] [NATIVE_JOIN] [${signalName}] Step 2/2 Complete: Execution probe succeeded.")
        } else {
            BaseFileSystemUtils.appendLog(mainLog, "[${lvl}] [ERROR] [NATIVE_JOIN] [${signalName}] Step 2/2 Failed: ${execError}")
            throw new IllegalStateException("[NATIVE_JOIN] Step 2 Failed: ${execError}")
        }
}