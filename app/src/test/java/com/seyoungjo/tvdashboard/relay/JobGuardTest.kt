package com.seyoungjo.tvdashboard.relay

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class JobGuardTest {
    private var stored: String? = null
    private fun guard() = JobGuard({ stored }, { stored = it })

    @Test
    fun skipsAfterMaxTries_evenAcrossRestarts() {
        val id = "1797219615678-c2912accc6f4"
        for (i in 1..JobGuard.MAX_TRIES) {
            val g = guard()                                  // 앱이 다시 켜져도(새 객체) 기록은 남는다
            val n = g.begin(id)
            assertEquals(i, n)
            assertFalse(g.exhausted(n))
            g.failed(id, IllegalStateException("고장 $i"))
        }
        val g = guard()
        val n = g.begin(id)
        assertTrue(g.exhausted(n))
        assertEquals("고장 ${JobGuard.MAX_TRIES}", g.lastError(id))
        g.done(id)
        assertEquals(1, g.begin(id))                         // 지운 뒤에는 처음부터
    }

    @Test
    fun successClearsAndOtherJobsIndependent() {
        val g = guard()
        g.begin("a"); g.failed("a", RuntimeException("x"))
        assertEquals(1, g.begin("b"))
        g.done("b")
        assertEquals(2, g.begin("a"))
        assertEquals("", g.lastError("b"))
    }

    @Test
    fun oldRecordsPruned() {
        val g = guard()
        g.begin("old", now = 0L)
        g.begin("new", now = 2L * 24 * 60 * 60_000)
        assertEquals(1, g.begin("old", now = 2L * 24 * 60 * 60_000))
    }

    @Test
    fun brokenStoreStartsFresh() {
        stored = "not json"
        assertEquals(1, guard().begin("x"))
    }
}
