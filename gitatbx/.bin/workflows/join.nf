nextflow.enable.dsl=2

include { NATIVE_JOIN } from '../processes/NATIVE_JOIN.nf'

workflow join {
    take:
        input_channels
        level_tag
        join_tag         // Explicit signal name passed from pipeline
        key_column
        scale_tag

    main:
        def lvlUpper = level_tag ? level_tag.toString().trim().toUpperCase() : "L1"

        if (lvlUpper == "L1") {
            def keyed_channels = input_channels.collect { ch ->
                ch.map { item ->
                    def file_obj = item instanceof List ? item[-1] : item
                    def matcher  = (file_obj.name =~ /^([^_]+_[^_]+)/)
                    def pid      = matcher ? matcher[0][1] : file_obj.name.replaceAll(/\..*$/, '')
                    return tuple(pid, file_obj)
                }
            }

            def joined_tuples = keyed_channels.inject { acc, ch -> 
                acc.join(ch, by: 0) 
            }

            def files_only = joined_tuples.map { tuple_data -> tuple_data.tail() }

            NATIVE_JOIN( files_only, join_tag, level_tag, key_column, scale_tag )

        } else if (lvlUpper == "L2") {
            def collected_channels = input_channels.collect { ch ->
                ch.collect().map { list ->
                    list.collect { item -> item instanceof List ? item[-1] : item }
                }
            }

            def cohort_files = collected_channels.inject { acc, ch ->
                acc.combine(ch).map { a, b -> [a, b].flatten() }
            }

            NATIVE_JOIN( cohort_files, join_tag, level_tag, key_column, scale_tag )

        } else {
            throw new IllegalArgumentException("[JOIN_WORKFLOW] Invalid level_tag parameter: '${level_tag}'. Must be 'L1' or 'L2'.")
        }

    emit:
        signal = NATIVE_JOIN.out.signal
}