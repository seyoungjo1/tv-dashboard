package com.seyoungjo.tvdashboard.relay

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ReadLaneTest {
    private fun ops(vararg names: String) = JSONArray().apply { names.forEach { put(JSONObject().put("op", it).put("path", "a/b")) } }

    @Test fun readsAreAllowed() {
        assertTrue(ReadLane.onlyReads(ops("get", "get", "ping")))
        assertTrue(ReadLane.onlyReads(ops("list")))
        assertTrue(ReadLane.onlyReads(JSONArray()))
    }

    @Test fun writesAreRefused() {
        assertFalse(ReadLane.onlyReads(ops("get", "delete")))
        assertFalse(ReadLane.onlyReads(ops("put")))
        assertFalse(ReadLane.onlyReads(ops("rename")))
        assertFalse(ReadLane.onlyReads(ops("apk")))
        assertFalse(ReadLane.onlyReads(JSONArray().put("x")))
    }
}
