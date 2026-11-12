package lib

class ChannelUtils {

    static Object mixChannelList(List channelList) {
        if (!channelList) return null
        def mixed = channelList[0].map { tuple_item -> tuple_item }
        (1..<channelList.size()).each { idx ->
            mixed = mixed.mix(channelList[idx].map { tuple_item -> tuple_item })
        }
        return mixed
    }

    /**
     * Safe wrapper to flatten, filter nulls, and mix channel inputs.
     */
    static Object mix(Object input) {
        if (input == null) return null
        def list = (input instanceof List) ? input : [input]
        def validList = list.findAll { it != null }
        if (validList.isEmpty()) return null
        return mixChannelList(validList)
    }
}