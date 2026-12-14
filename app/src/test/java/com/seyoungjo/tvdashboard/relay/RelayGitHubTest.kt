package com.seyoungjo.tvdashboard.relay

import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.nio.file.Files
import java.security.MessageDigest
import java.util.Base64
import java.util.concurrent.atomic.AtomicInteger

/**
 * 진짜 TV 코드(GitHubApi · RelayClient)를 가짜 GitHub(HTTP 서버)에 붙여 시험한다 — 1.11.6
 *  · GitHub 이 400 으로 거절해도 그 요청만 다시 보내 결과가 올라간다
 *  · TV 가 올리는 조각은 512KB 이하 (GitHub 은 요청 하나가 1분 남짓 넘으면 거절 — TV 회선 초당 약 40KB)
 *  · PC 가 지운(초기화·취소) 작업은 다음 조각에서 바로 그만둔다
 *  · 목록 주소 끝에 '/' 를 붙이지 않고, 받은 목록에서 prefix 로 거른다
 */
class RelayGitHubTest {
    private val key = Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(32) { (it * 7).toByte() })
    private val crypto = RelayCrypto(key)
    private val tv = "osan1"

    private lateinit var server: ServerSocket
    private val objects = HashMap<String, Any>()            // sha → ByteArray(blob) | JSONObject(tree/commit)
    private val refs = LinkedHashMap<String, String>()      // "heads/…" → sha
    private val paths = ArrayList<String>()
    private val blobSizes = ArrayList<Int>()
    private val fail400 = AtomicInteger(0)                  // 다음 POST git/blobs 몇 번을 400 으로 거절할지
    @Volatile private var onBlobRead: ((String) -> Unit)? = null

    private class Reply(val code: Int, val body: ByteArray = ByteArray(0), val type: String = "application/json")

    private fun sha(data: ByteArray): String = MessageDigest.getInstance("SHA-1").digest(data).joinToString("") { "%02x".format(it) }
    private fun js(o: Any): ByteArray = o.toString().toByteArray(Charsets.UTF_8)

    /** 가짜 GitHub: 요청 하나 처리 */
    private fun handle(m: String, path: String, body: ByteArray): Reply {
        synchronized(paths) { paths.add("$m $path") }
        if (m == "POST" && path == "git/blobs") {
            if (fail400.getAndUpdate { v -> if (v > 0) v - 1 else 0 } > 0) {
                return Reply(400, "<html><body>Bad Request</body></html>".toByteArray(), "text/html")
            }
            val data = Base64.getDecoder().decode(JSONObject(String(body, Charsets.UTF_8)).getString("content"))
            val s = sha(data)
            synchronized(objects) { objects[s] = data; blobSizes.add(data.size) }
            return Reply(201, js(JSONObject().put("sha", s)))
        }
        if (m == "POST" && (path == "git/trees" || path == "git/commits")) {
            val o = JSONObject(String(body, Charsets.UTF_8))
            val s = sha(body)
            synchronized(objects) { objects[s] = o }
            return Reply(201, js(JSONObject().put("sha", s)))
        }
        if (m == "POST" && path == "git/refs") {
            val o = JSONObject(String(body, Charsets.UTF_8))
            val r = o.getString("ref").removePrefix("refs/")
            synchronized(refs) {
                if (refs.containsKey(r)) return Reply(422, js(JSONObject().put("message", "Reference already exists")))
                refs[r] = o.getString("sha")
            }
            return Reply(201, js(JSONObject()))
        }
        if (m == "DELETE" && path.startsWith("git/refs/")) {
            val gone = synchronized(refs) { refs.remove(path.removePrefix("git/refs/")) }
            return if (gone != null) Reply(204) else Reply(422, js(JSONObject()))
        }
        if (m == "GET" && path.startsWith("git/matching-refs/")) {
            val pre = path.removePrefix("git/matching-refs/")
            val arr = JSONArray()
            synchronized(refs) {
                for ((k, v) in refs) if (k.startsWith(pre)) arr.put(JSONObject().put("ref", "refs/$k").put("object", JSONObject().put("sha", v)))
            }
            return Reply(200, js(arr))
        }
        if (m == "GET" && path.startsWith("git/ref/")) {
            val v = synchronized(refs) { refs[path.removePrefix("git/ref/")] }
            return if (v == null) Reply(404, js(JSONObject().put("message", "Not Found")))
            else Reply(200, js(JSONObject().put("object", JSONObject().put("sha", v))))
        }
        if (m == "GET" && path.startsWith("git/commits/")) {           // 실제 GitHub 처럼 tree 는 {sha} 객체로
            val o = synchronized(objects) { objects[path.substringAfterLast('/')] } as JSONObject
            return Reply(200, js(JSONObject().put("sha", path.substringAfterLast('/')).put("tree", JSONObject().put("sha", o.getString("tree")))))
        }
        if (m == "GET" && path.startsWith("git/trees/")) {
            val o = synchronized(objects) { objects[path.substringAfterLast('/')] } as JSONObject
            return Reply(200, js(o))
        }
        if (m == "GET" && path.startsWith("git/blobs/")) {
            val s = path.removePrefix("git/blobs/")
            onBlobRead?.invoke(s)
            val b = synchronized(objects) { objects[s] } as ByteArray
            return Reply(200, b, "application/octet-stream")
        }
        return Reply(404, js(JSONObject()))
    }

    private fun serve(sock: Socket) {
        sock.use { so ->
            val inp = so.getInputStream()
            fun line(): String {
                val b = ByteArrayOutputStream()
                while (true) {
                    val c = inp.read()
                    if (c < 0 || c == '\n'.code) break
                    if (c != '\r'.code) b.write(c)
                }
                return b.toString("UTF-8")
            }
            val req = line().split(" ")
            var len = 0
            while (true) {
                val h = line()
                if (h.isEmpty()) break
                if (h.lowercase().startsWith("content-length:")) len = h.substringAfter(':').trim().toInt()
            }
            val body = ByteArray(len)
            var off = 0
            while (off < len) { val n = inp.read(body, off, len - off); if (n < 0) break; off += n }
            val path = java.net.URI(req[1]).rawPath.removePrefix("/repos/o/relay/")
            val r = try { handle(req[0], path, body) } catch (e: Exception) { Reply(500, js(JSONObject().put("message", e.toString()))) }
            val out = so.getOutputStream()
            val text = if (r.code == 204) "No Content" else "X"
            out.write(("HTTP/1.1 ${r.code} $text\r\nContent-Type: ${r.type}\r\nContent-Length: ${r.body.size}\r\nConnection: close\r\n\r\n").toByteArray())
            out.write(r.body)
            out.flush()
        }
    }

    @Before fun start() {
        server = ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"))
        Thread {
            while (!server.isClosed) {
                val s = try { server.accept() } catch (e: Exception) { break }
                Thread { serve(s) }.apply { isDaemon = true }.start()
            }
        }.apply { isDaemon = true }.start()
    }

    @After fun stop() { server.close() }

    private fun api() = GitHubApi("o/relay", "tok", "http://127.0.0.1:${server.localPort}")
    private fun client() = RelayClient(api(), crypto, tv)

    /** PC 가 하는 것처럼 작업 하나를 우편함에 넣는다 (조각 = chunks) */
    private fun submit(id: String, path: String, chunks: List<ByteArray>): String {
        val a = api()
        val blobs = LinkedHashMap<String, String>()
        val names = JSONArray()
        chunks.forEachIndexed { i, c -> blobs["d$i"] = a.createBlob(crypto.seal(c, RelayCrypto.aad(tv, "job", id, "d$i"))); names.put("d$i") }
        val all = chunks.fold(ByteArray(0)) { acc, b -> acc + b }
        val sha256 = MessageDigest.getInstance("SHA-256").digest(all).joinToString("") { "%02x".format(it) }
        val man = JSONObject().put("v", 1).put("id", id).put("ops", JSONArray().put(JSONObject().put("op", "put").put("path", path)
            .put("chunks", names).put("size", all.size).put("sha256", sha256)))
        blobs["m"] = a.createBlob(crypto.seal(man.toString().toByteArray(), RelayCrypto.aad(tv, "job", id, "m")))
        a.createBranch("relay/$tv/job/$id", a.createOrphanCommitOfBlobs(blobs, "job"))
        return id
    }

    @Test fun listsWithoutTrailingSlashAndFilters() {
        submit("1700000000001-aaaaaa", "main/a.txt", listOf("a".toByteArray()))
        api().createBranch("relay/$tv/jobX/1700000000002-bbbbbb", api().createOrphanCommit(mapOf("m" to ByteArray(1)), "x"))
        val jobs = client().pendingJobs()
        assertEquals(listOf("1700000000001-aaaaaa"), jobs.map { it.id })
        assertTrue(paths.none { it.startsWith("GET git/matching-refs/") && it.endsWith("/") })
    }

    @Test fun resultSurvives400AndUsesSmallChunks() {
        val c = client()
        val f = Files.createTempFile("att", ".bin").toFile()
        f.writeBytes(ByteArray(1_300_000) { (it % 251).toByte() })
        fail400.set(2)                                      // 처음 두 번은 GitHub 이 400 으로 거절
        val entry = JSONObject().put("op", "get").put("path", "main/big.bin")
        c.writeResult("1700000000003-cccccc", JSONObject().put("ok", true).put("results", JSONArray().put(entry)), listOf(entry to f))
        assertNotNull(refs["heads/relay/$tv/res/1700000000003-cccccc"])
        assertEquals(3, entry.getJSONArray("chunks").length())                 // 1.3MB → 512KB 조각 3개
        assertTrue("조각이 512KB+봉투 이하", blobSizes.all { it <= RelayClient.CHUNK + 64 })
        f.delete()
    }

    @Test fun cancelledJobStopsAtNextChunk() {
        val c = client()
        val id = submit("1700000000004-dddddd", "main/big.mp4", List(5) { ByteArray(1000) { i -> i.toByte() } })
        val job = c.pendingJobs().single()
        val (man, files) = c.open(job)
        val reads = AtomicInteger(0)
        onBlobRead = { if (reads.incrementAndGet() == 2) synchronized(refs) { refs.remove("heads/relay/$tv/job/$id") } }   // 두 번째 조각을 받는 중에 PC 가 초기화
        val out = ByteArrayOutputStream()
        assertThrows(RelayClient.Cancelled::class.java) {
            c.readChunks(job, files, man.getJSONArray("ops").getJSONObject(0).getJSONArray("chunks"), out)
        }
        assertTrue("남은 조각은 받지 않는다", reads.get() < 5)
        assertFalse(c.alive(job))
    }

    @Test fun cancelledResultStopsUploading() {
        val c = client()
        val f = Files.createTempFile("att", ".bin").toFile()
        f.writeBytes(ByteArray(RelayClient.CHUNK * 4))
        val entry = JSONObject().put("op", "get").put("path", "main/x.bin")
        var n = 0
        assertThrows(RelayClient.Cancelled::class.java) {
            c.writeResult("1700000000005-eeeeee", JSONObject(), listOf(entry to f), alive = { ++n < 2 })
        }
        assertTrue("취소 뒤로는 올리지 않는다", blobSizes.size <= 2)
        assertTrue(refs.keys.none { it.contains("/res/") })
        f.delete()
    }
}
