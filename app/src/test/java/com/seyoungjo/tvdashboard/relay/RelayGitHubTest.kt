package com.seyoungjo.tvdashboard.relay

import com.sun.net.httpserver.HttpExchange
import com.sun.net.httpserver.HttpServer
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
import java.net.InetSocketAddress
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

    private lateinit var server: HttpServer
    private val objects = HashMap<String, Any>()            // sha → ByteArray(blob) | JSONObject(tree/commit)
    private val refs = LinkedHashMap<String, String>()      // "heads/…" → sha
    private val paths = ArrayList<String>()
    private val blobSizes = ArrayList<Int>()
    val fail400 = AtomicInteger(0)                          // 다음 POST git/blobs 몇 번을 400 으로 거절할지
    var onBlobRead: ((String) -> Unit)? = null

    private fun sha(data: ByteArray) = MessageDigest.getInstance("SHA-1").digest(data).joinToString("") { "%02x".format(it) }

    private fun send(x: HttpExchange, code: Int, body: ByteArray = ByteArray(0), type: String = "application/json") {
        x.responseHeaders.add("Content-Type", type)
        x.sendResponseHeaders(code, if (body.isEmpty()) -1 else body.size.toLong())
        if (body.isNotEmpty()) x.responseBody.use { it.write(body) } else x.close()
    }

    @Before fun start() {
        server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/") { x ->
            try {
                val path = x.requestURI.rawPath.removePrefix("/repos/o/relay/")
                val m = x.requestMethod
                synchronized(paths) { paths.add("$m $path") }
                val body = x.requestBody.readBytes()
                when {
                    m == "POST" && path == "git/blobs" -> {
                        if (fail400.getAndUpdate { maxOf(0, it - 1) } > 0) {
                            send(x, 400, "<html><body>Bad Request</body></html>".toByteArray(), "text/html")
                        } else {
                            val data = Base64.getDecoder().decode(JSONObject(String(body)).getString("content"))
                            val s = sha(data); synchronized(objects) { objects[s] = data; blobSizes.add(data.size) }
                            send(x, 201, JSONObject().put("sha", s).toString().toByteArray())
                        }
                    }
                    m == "POST" && (path == "git/trees" || path == "git/commits") -> {
                        val o = JSONObject(String(body)); val s = sha(body)
                        synchronized(objects) { objects[s] = o }
                        send(x, 201, JSONObject().put("sha", s).toString().toByteArray())
                    }
                    m == "POST" && path == "git/refs" -> {
                        val o = JSONObject(String(body)); val r = o.getString("ref").removePrefix("refs/")
                        synchronized(refs) {
                            if (refs.containsKey(r)) send(x, 422, "{\"message\":\"Reference already exists\"}".toByteArray())
                            else { refs[r] = o.getString("sha"); send(x, 201, "{}".toByteArray()) }
                        }
                    }
                    m == "DELETE" && path.startsWith("git/refs/") -> {
                        val r = path.removePrefix("git/refs/")
                        synchronized(refs) { if (refs.remove(r) != null) send(x, 204) else send(x, 422, "{}".toByteArray()) }
                    }
                    m == "GET" && path.startsWith("git/matching-refs/") -> {
                        val pre = path.removePrefix("git/matching-refs/")
                        val arr = JSONArray()
                        synchronized(refs) { refs.filterKeys { it.startsWith(pre) }.forEach { (k, v) -> arr.put(JSONObject().put("ref", "refs/$k").put("object", JSONObject().put("sha", v))) } }
                        send(x, 200, arr.toString().toByteArray())
                    }
                    m == "GET" && path.startsWith("git/ref/") -> {
                        val r = path.removePrefix("git/ref/")
                        val v = synchronized(refs) { refs[r] }
                        if (v == null) send(x, 404, "{\"message\":\"Not Found\"}".toByteArray())
                        else send(x, 200, JSONObject().put("object", JSONObject().put("sha", v)).toString().toByteArray())
                    }
                    m == "GET" && path.startsWith("git/commits/") -> {
                        val o = synchronized(objects) { objects[path.removePrefix("git/commits/")] } as JSONObject
                        send(x, 200, o.toString().toByteArray())
                    }
                    m == "GET" && path.startsWith("git/trees/") -> {
                        val o = synchronized(objects) { objects[path.removePrefix("git/trees/")] } as JSONObject
                        send(x, 200, o.toString().toByteArray())
                    }
                    m == "GET" && path.startsWith("git/blobs/") -> {
                        val s = path.removePrefix("git/blobs/")
                        onBlobRead?.invoke(s)
                        send(x, 200, synchronized(objects) { objects[s] } as ByteArray, "application/octet-stream")
                    }
                    else -> send(x, 404, "{}".toByteArray())
                }
            } catch (e: Exception) {
                send(x, 500, "{\"message\":\"${e.javaClass.simpleName}\"}".toByteArray())
            }
        }
        server.start()
    }

    @After fun stop() { server.stop(0) }

    private fun api() = GitHubApi("o/relay", "tok", "http://127.0.0.1:${server.address.port}")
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
