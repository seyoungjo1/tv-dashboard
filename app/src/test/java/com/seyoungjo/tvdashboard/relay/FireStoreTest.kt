package com.seyoungjo.tvdashboard.relay

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.file.Files
import java.util.Base64

/**
 * 진짜 TV 코드(FireStore · RelayClient)를 가짜 Firebase(pc/tests/fake_firebase.py — CI 가 띄우고 FAKE_FIREBASE 에 주소)에 붙여 시험한다.
 * PC 프로그램과 같은 상자 이름이 나오는지, 가져가면 지워지는지, 종(etag)이 그대로면 목록을 다시 읽지 않는지.
 */
class FireStoreTest {
    private val key = Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(32) { (it * 7).toByte() })
    private val crypto = RelayCrypto(key)
    private val tv = "osan1"

    private fun ep(): FireConfig.Ep {
        val base = System.getenv("FAKE_FIREBASE")
        assumeTrue("FAKE_FIREBASE 없음 (CI 에서만)", !base.isNullOrEmpty())
        return FireConfig.Ep("$base/auth", "$base/token", "$base/fs", "$base/db", "", "demo", "fake-key")
    }

    @Test
    fun boxNameIsSameAsPc() {
        // PC: tvrelay.firebase.box_of 로 같은 키를 넣어 얻은 값
        assertEquals("tJPfmJaTk2vaPgcExPde42XJdDEKpoiaoX0zPHb5_Kg", FireStore.boxOf(key))
        assertEquals("osan1" to "job", FireStore.lane("relay/osan1/job/1-a"))
        assertEquals("a,b" to "state", FireStore.lane("relay/a.b/state"))
        assertNull(FireStore.lane("relay/pair/abc"))
    }

    @Test
    fun jobRoundTripAndEverythingIsDeleted() {
        val st = FireStore(FireStore.boxOf(key), ep())
        val c = RelayClient(st, crypto, tv)
        // PC 처럼 작업을 올린다 (조각 3개)
        val id = "${System.currentTimeMillis()}-abcdef"
        val data = ByteArray(2_300_000) { (it % 251).toByte() }
        val names = JSONArray()
        val blobs = LinkedHashMap<String, String>()
        var i = 0
        while (i * 960 * 1024 < data.size) {
            val part = data.copyOfRange(i * 960 * 1024, minOf(data.size, (i + 1) * 960 * 1024))
            blobs["d$i"] = st.createBlob(crypto.seal(part, RelayCrypto.aad(tv, "job", id, "d$i")))
            names.put("d$i"); i++
        }
        val sha = java.security.MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }
        val man = JSONObject().put("v", 1).put("id", id).put("ops", JSONArray().put(JSONObject().put("op", "put").put("path", "main/v.mp4")
            .put("chunks", names).put("size", data.size).put("sha256", sha)))
        blobs["m"] = st.createBlob(crypto.seal(man.toString().toByteArray(), RelayCrypto.aad(tv, "job", id, "m")))
        st.createBranch("relay/$tv/job/$id", st.createOrphanCommitOfBlobs(blobs, "job"))

        // TV: 목록 → 열기 → 조각 풀기
        val jobs = c.pendingJobs()
        assertEquals(listOf(id), jobs.map { it.id })
        assertEquals(emptyList<RelayClient.Job>(), c.pendingJobs())        // 종이 그대로 → 빈 목록 (다시 읽지 않음)
        val (m, files) = c.open(jobs[0])
        val out = ByteArrayOutputStream()
        val (n, got) = c.readChunks(jobs[0], files, m.getJSONArray("ops").getJSONObject(0).getJSONArray("chunks"), out)
        assertEquals(data.size.toLong(), n)
        assertEquals(sha, got)
        assertArrayEquals(data, out.toByteArray())

        // 결과(첨부 파일 포함) 올리고 작업 지우기
        val f = Files.createTempFile("res", ".bin").toFile()
        f.writeBytes(ByteArray(700_000) { 7 })
        c.writeResult(id, JSONObject().put("v", 1).put("id", id).put("ok", true), listOf(JSONObject().put("op", "get") to f))
        c.deleteJob(jobs[0])
        assertNull(st.refSha("relay/$tv/job/$id"))
        assertNotNull(st.refSha("relay/$tv/res/$id"))
        // PC 가 결과를 읽고 지운다
        st.deleteBranch("relay/$tv/res/$id")
        assertNull(st.refSha("relay/$tv/res/$id"))
        assertTrue(st.matchingRefs("relay/$tv/", null)!!.first.isEmpty())
    }

    @Test
    fun stateIsReplacedNotPiledUp() {
        val st = FireStore(FireStore.boxOf(key), ep())
        val c = RelayClient(st, crypto, tv)
        c.publishState(JSONObject().put("time", 1))
        val first = st.refSha("relay/$tv/state")
        c.publishState(JSONObject().put("time", 2))
        val second = st.refSha("relay/$tv/state")
        assertTrue(first != null && second != null && first != second)
        // 예전 상태 묶음은 지워졌다
        try { st.commitFiles(first!!); throw AssertionError("예전 상태가 남아 있음") } catch (e: GitHubApi.ApiError) { assertEquals(404, e.code) }
    }

    @Test
    fun pairDocIsReadAndDeleted() {
        val e = ep()
        val st = FireStore("-", e)
        assertNull(st.pairGet("0123456789abcdef"))
    }
}
