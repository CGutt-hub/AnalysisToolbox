nextflow.enable.dsl=2

include { NATIVE_JOIN } from '../processes/NATIVE_JOIN.nf'
include { FINALIZE }    from '../processes/FINALIZE.nf'  // Passe diesen Pfad an (z.B. '../processes/FINALIZE.nf' oder './FINALIZE.nf')

workflow finalize {
    take:
        root_signals
        copy_signals
        sync_trigger_signals
        level
        key_column            
        scale_tag             

    main:
        def lvlUpper = level.toString().trim().toUpperCase()
        def projectNameVal = params.project_name.toString().trim()
        def prefix = "${projectNameVal}_"

        if (lvlUpper == "L1") {
            def rootList = (root_signals instanceof List) ? root_signals : [root_signals]
            def validRootList = rootList.findAll { item -> item != null }
            if (validRootList.isEmpty()) {
                throw new IllegalArgumentException("[FINALIZE_WORKFLOW] L1 requires at least one root_signal channel.")
            }

            // 1. Root-Signale pro Teilnehmer gruppieren (verhindert Cartesian Product)
            def keyed_channels = validRootList.collect { ch ->
                ch.map { item ->
                    def file_obj = item instanceof List ? item[-1] : item
                    def fn = file_obj.name
                    if (!fn.startsWith(prefix)) {
                        throw new IllegalArgumentException("[FINALIZE_WORKFLOW] CRITICAL: Input file '${fn}' violates strict naming convention.")
                    }
                    def rawPid = fn.substring(prefix.length()).split("[_\\.-]")[0]
                    def pid = prefix + rawPid
                    return tuple(pid, file_obj)
                }.groupTuple(by: 0)
            }

            // 2. Master-Join über alle Root-Kanäle durchführen
            def joined_tuples = keyed_channels.inject { acc, ch -> 
                acc.join(ch, by: 0) 
            }

            // 3. Kardinalität prüfen (Fail-Fast bei Mehrfach-Emissionen)
            def validated_tuples = joined_tuples.map { tuple_data ->
                def pid = tuple_data[0]
                def files = tuple_data.tail()
                files.each { fList ->
                    if (fList instanceof Collection && fList.size() > 1) {
                        throw new IllegalStateException("[FINALIZE_WORKFLOW] Fail-Fast Error: Multiple entries for participant '${pid}' in root signals.")
                    }
                }
                return tuple_data
            }

            def files_only = validated_tuples.map { tuple_data -> 
                tuple_data.tail().collect { fList -> fList instanceof Collection ? fList[0] : fList }
            }

            // 4. Masterdatei via NATIVE_JOIN erzeugen ("master" -> {project}_{pid}_master.parquet)
            NATIVE_JOIN( files_only, "master", "L1", key_column, scale_tag )

            def ch_master = NATIVE_JOIN.out.signal
            
            // 5. Sync-Trigger und Copy-Signale bündeln
            def ch_sync = (sync_trigger_signals instanceof Collection) ? 
                sync_trigger_signals.inject(sync_trigger_signals[0]) { acc, ch -> acc.mix(ch) }.collect().ifEmpty([]) : 
                sync_trigger_signals.collect().ifEmpty([])

            def ch_copy = (copy_signals instanceof Collection) ? 
                copy_signals.inject(copy_signals[0]) { acc, ch -> acc.mix(ch) }.collect().ifEmpty([]) : 
                (copy_signals ? copy_signals.collect().ifEmpty([]) : channel.value([]))

            // 6. FINALIZE pro Teilnehmer ausführen
            FINALIZE( ch_master, ch_copy, ch_sync, "L1" )

        } else if (lvlUpper == "L2") {
            def ch_root = (root_signals instanceof Collection) ? root_signals.inject(root_signals[0]) { acc, ch -> acc.mix(ch) } : root_signals
            def ch_copy = (copy_signals instanceof Collection) ? copy_signals.inject(copy_signals[0]) { acc, ch -> acc.mix(ch) } : copy_signals

            if (!ch_root) {
                throw new IllegalArgumentException("[FINALIZE_WORKFLOW] L2 requires at least one root_signal channel.")
            }

            def ch_root_val = ch_root.collect().ifEmpty([])
            def ch_copy_val = ch_copy ? ch_copy.collect().ifEmpty([]) : channel.value([])
            def ch_sync_val = channel.value([])

            FINALIZE( ch_root_val, ch_copy_val, ch_sync_val, "L2" )
        } else {
            throw new IllegalArgumentException("[FINALIZE_WORKFLOW] Invalid level parameter: '${level}'. Must be 'L1' or 'L2'.")
        }

    emit:
        signal = (lvlUpper == "L1")
            ? FINALIZE.out.signal.collect()
            : FINALIZE.out.signal
}