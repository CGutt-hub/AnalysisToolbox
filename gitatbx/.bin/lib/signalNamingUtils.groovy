package lib

class SignalNamingUtils {

    static String cleanSignalName(String rawSignalName, String fallback = "output") {
        if (!rawSignalName || rawSignalName.trim().isEmpty()) return fallback
        return rawSignalName.trim()
            .replaceAll(/^["']|["']$/, '')
            .replaceAll(/[^A-Za-z0-9._-]/, '_')
            .replaceAll(/_+/, '_')
    }

    static String getTargetFilename(String prefix, String signalName, String extension = "parquet") {
        def cleanPrefix = prefix ? prefix.trim() : "unknown"
        def cleanSignal = cleanSignalName(signalName)
        def ext = extension.startsWith('.') ? extension.substring(1) : extension
        return "${cleanPrefix}_${cleanSignal}.${ext}"
    }

    static String getCohortFilename(String projectName, String signalName, String extension = "parquet") {
        def cleanProject = projectName ? projectName.trim() : "project"
        def cleanSignal = cleanSignalName(signalName)
        def ext = extension.startsWith('.') ? extension.substring(1) : extension
        return "${cleanProject}_binned_${cleanSignal}.${ext}"
    }

    /**
     * Takes the exact process import alias verbatim with zero stripping.
     * Ensures unique steps sharing the same script never collide.
     */
    static String getTargetFilenameFromTask(String prefix, String taskProcess, String extension = "parquet") {
        def processAlias = taskProcess ? taskProcess.tokenize(':').last().toLowerCase() : "output"
        def cleanSignal = processAlias
            .replaceAll(/[^A-Za-z0-9._-]/, '_')
            .replaceAll(/_+/, '_')
        return getTargetFilename(prefix, cleanSignal, extension)
    }

    static String getCohortFilenameFromTask(String projectName, String taskProcess, String extension = "parquet") {
        def processAlias = taskProcess ? taskProcess.tokenize(':').last().toLowerCase() : "output"
        def cleanSignal = processAlias
            .replaceAll(/[^A-Za-z0-9._-]/, '_')
            .replaceAll(/_+/, '_')
        return getCohortFilename(projectName, cleanSignal, extension)
    }
}