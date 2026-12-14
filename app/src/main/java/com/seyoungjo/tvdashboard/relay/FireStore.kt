package com.seyoungjo.tvdashboard.relay

import android.util.Log
import com.seyoungjo.tvdashboard.data.AppSettings
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.ByteArrayOutputStream
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.SecureRandom
import java.util.Base64
import java.util.concurrent.ConcurrentHashMap
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * Firebase 중계 (1.12.0~) — PC tvrelay/firebase.py 와 짝. 규격: docs/firebase-relay.md
 *
 *  Firestore  b/<상자>/o/<id>   조각 {d: 암호화된 내용(bytes ≤ 1MB), t}
 *             b/<상자>/c/<id>   묶음 {f: {조각 이름: 조각 id}, t, m}
 *             b/<상자>/r/<이름표> {n: "relay/<tv>/job/<작업 id>", c: 묶음 id, t}     (이름표 = 이름의 '/' 를 '~' 로)
 *             p/<연결 id>       연결 코드로 처음 연결할 때만
 *  Realtime   b/<상자>/v/<tv>/<줄>  그 줄의 이름표가 바뀔 때마다 새 값 (종) — TV 는 이것을 실시간으로 듣고(FireBell) 바로 가져간다
 *  상자 = base64url(HMAC-SHA256(암호키 32바이트, "tvrelay-box-v1")) 43자.
 * 이름표를 지우면 그 묶음·조각도 함께 지운다 → 가져간 것은 Firebase 에 남지 않는다.
 */
class FireStore(val box: String, private val ep: FireConfig.Ep = FireConfig.ep()) : GitStore {
    override val label get() = "Firebase"
    private val auth = FireAuth.of(ep)
    private val docRoot = "projects/${ep.project}/databases/(default)/documents"
    private val vcache = HashMap<String, Pair<Long, JSONObject>>()
    private val mcache = HashMap<String, Pair<String, List<Pair<String, String>>>>()

    // ── 낮은 단계 ──
    private fun fs(method: String, path: String, body: JSONObject? = null, ok: Set<Int> = setOf(200)): FireHttp.Resp {
        val url = "${ep.fs}/v1/$docRoot$path"
        var wait = 1000L
        var force = false
        for (attempt in 1..4) {
            val r = try {
                FireHttp.call(method, url, body?.toString()?.toByteArray(Charsets.UTF_8), mapOf("Authorization" to "Bearer " + auth.token(force)))
            } catch (e: java.io.IOException) {
                if (attempt == 4) throw e
                sleep(wait); wait *= 2; continue
            }
            force = false
            if (r.code in ok) return r
            if (r.code == 401 && attempt < 4) { force = true; continue }
            if ((r.code == 429 || r.code >= 500) && attempt < 4) { sleep(wait); wait *= 2; continue }
            val msg = FireHttp.message(r.body)
            throw GitHubApi.ApiError(r.code, if (r.code == 403) "Firebase 가 거절했습니다 (403) — 보안 규칙 확인. $msg"
                else "Firebase 오류 ${r.code} $msg [$method ${path.takeLast(40)}]")
        }
        throw GitHubApi.ApiError(0, "Firebase 응답 없음")
    }

    private fun db(method: String, path: String, body: String? = null): String {
        var wait = 1000L
        var force = false
        for (attempt in 1..4) {
            val url = "${ep.db.trimEnd('/')}/b/$box/$path.json?auth=" + URLEncoder.encode(auth.token(force), "UTF-8") +
                (if (ep.ns.isNotEmpty()) "&ns=${ep.ns}" else "")
            val r = try { FireHttp.call(method, url, body?.toByteArray(Charsets.UTF_8)) } catch (e: java.io.IOException) {
                if (attempt == 4) throw e
                sleep(wait); wait *= 2; continue
            }
            force = false
            if (r.code == 200) return r.body.toString(Charsets.UTF_8)
            if (r.code == 401 && attempt < 4) { force = true; continue }
            if ((r.code == 429 || r.code >= 500) && attempt < 4) { sleep(wait); wait *= 2; continue }
            throw GitHubApi.ApiError(r.code, "Firebase(Realtime) 오류 ${r.code} ${FireHttp.message(r.body)}")
        }
        throw GitHubApi.ApiError(0, "Firebase 응답 없음")
    }

    private fun sleep(ms: Long) { try { Thread.sleep(ms) } catch (_: InterruptedException) { Thread.currentThread().interrupt() } }

    private fun docPath(coll: String, id: String) = "/b/$box/$coll/$id"
    private fun fullName(coll: String, id: String) = "$docRoot/b/$box/$coll/$id"

    private fun get(coll: String, id: String): JSONObject? {
        val r = fs("GET", docPath(coll, id), ok = setOf(200, 404))
        if (r.code != 200) return null
        return JSONObject(r.body.toString(Charsets.UTF_8)).optJSONObject("fields") ?: JSONObject()
    }

    /** 문서 쓰기(있으면 덮어씀)·지우기를 한 번에 — :commit (HttpURLConnection 은 PATCH 를 못 보내므로 쓰기도 commit 으로) */
    private fun commit(writes: List<JSONObject>) {
        for (part in writes.chunked(400)) fs("POST", ":commit", JSONObject().put("writes", JSONArray(part)))
    }

    private fun upsert(coll: String, id: String, fields: JSONObject) =
        commit(listOf(JSONObject().put("update", JSONObject().put("name", fullName(coll, id)).put("fields", fields))))

    /** 받기 진행: Realtime DB b/<상자>/g/<tv>/<작업 id> = "올린 바이트/전체" (끝나면 지움). Firestore 읽기·쓰기 한도를 쓰지 않는다 */
    override fun progress(tv: String, id: String, done: Long, total: Long) {
        try {
            val path = "g/${tvKey(tv)}/$id"
            if (done < 0) db("DELETE", path) else db("PUT", path, JSONObject.quote("$done/$total"))
        } catch (e: Exception) { Log.w("FireStore", "progress: ${e.message}") }
    }

    private fun bump(branch: String) {
        val lane = lane(branch) ?: return
        db("PUT", "v/${lane.first}/${lane.second}", JSONObject.quote("${System.currentTimeMillis()}-${hex(3)}"))
        synchronized(vcache) { vcache.remove(lane.first) }
    }

    /** 그 TV 의 줄별 종 값. FireBell 이 듣고 있으면 그 값(읽기 없음), 아니면 Realtime DB 에서 한 번 읽는다 (1.5초 기억) */
    private fun versions(tvk: String): JSONObject {
        FireBell.live("$box/$tvk")?.let { return it }
        synchronized(vcache) {
            vcache[tvk]?.let { if (System.currentTimeMillis() - it.first < 1500) return it.second }
        }
        val text = db("GET", "v/$tvk")
        val v = try { if (text.trim().startsWith("{")) JSONObject(text) else JSONObject() } catch (e: Exception) { JSONObject() }
        synchronized(vcache) { vcache[tvk] = System.currentTimeMillis() to v }
        return v
    }

    private fun queryRefs(where: JSONObject, orderByName: Boolean, limit: Int = 0): List<JSONObject> {
        val q = JSONObject().put("from", JSONArray().put(JSONObject().put("collectionId", "r"))).put("where", where)
        if (orderByName) q.put("orderBy", JSONArray().put(JSONObject().put("field", JSONObject().put("fieldPath", "n"))))
        if (limit > 0) q.put("limit", limit)
        val r = fs("POST", "/b/$box:runQuery", JSONObject().put("structuredQuery", q))
        val arr = JSONArray(r.body.toString(Charsets.UTF_8))
        return (0 until arr.length()).mapNotNull { arr.getJSONObject(it).optJSONObject("document")?.optJSONObject("fields") }
    }

    private fun filter(field: String, op: String, value: String) = JSONObject().put("fieldFilter", JSONObject()
        .put("field", JSONObject().put("fieldPath", field)).put("op", op).put("value", JSONObject().put("stringValue", value)))

    private fun listRefs(prefix: String): List<Pair<String, String>> {
        val where = JSONObject().put("compositeFilter", JSONObject().put("op", "AND").put("filters", JSONArray()
            .put(filter("n", "GREATER_THAN_OR_EQUAL", prefix)).put(filter("n", "LESS_THAN", prefix + ""))))
        return queryRefs(where, true).mapNotNull { f ->
            val n = f.optJSONObject("n")?.optString("stringValue") ?: return@mapNotNull null
            val c = f.optJSONObject("c")?.optString("stringValue") ?: return@mapNotNull null
            if (n.startsWith(prefix)) n to c else null
        }
    }

    /** prefix 의 목록 (종이 그대로면 기억해 둔 것 — Firestore 를 읽지 않는다). 돌려주는 값: (목록, 종 값) */
    private fun cached(prefix: String): Pair<List<Pair<String, String>>, String?> {
        val lane = lane(prefix) ?: return listRefs(prefix) to null
        val ver = versions(lane.first).opt(lane.second)?.toString() ?: "0"
        synchronized(mcache) { mcache[prefix]?.let { if (it.first == ver) return it.second to ver } }
        val list = listRefs(prefix)
        synchronized(mcache) { mcache[prefix] = ver to list }
        return list to ver
    }

    // ── GitStore ──
    override fun matchingRefs(prefix: String, etag: String?): Pair<List<Pair<String, String>>, String?>? {
        val (list, ver) = cached(prefix)
        if (ver != null && etag == ver) return null
        return list to ver
    }

    override fun refSha(branch: String): String? {
        if (lane(branch) != null) {
            val p = branch.split('/')
            val pre = p.take(3).joinToString("/") + if (p.size > 3) "/" else ""
            return cached(pre).first.firstOrNull { it.first == branch }?.second
        }
        return refShaFresh(branch)
    }

    private fun refShaFresh(branch: String): String? =
        get("r", rid(branch))?.optJSONObject("c")?.optString("stringValue")?.ifEmpty { null }

    override fun commitFiles(commitSha: String): Map<String, String> {
        val f = get("c", commitSha) ?: throw GitHubApi.ApiError(404, "Firebase: 묶음이 없습니다 (이미 지워짐)")
        val m = f.optJSONObject("f")?.optJSONObject("mapValue")?.optJSONObject("fields") ?: JSONObject()
        return m.keys().asSequence().associateWith { m.getJSONObject(it).getString("stringValue") }
    }

    override fun blob(sha: String): ByteArray {
        val f = get("o", sha) ?: throw GitHubApi.ApiError(404, "Firebase: 조각이 없습니다 (이미 지워짐)")
        return Base64.getDecoder().decode(f.getJSONObject("d").getString("bytesValue"))
    }

    override fun createBlob(data: ByteArray): String {
        require(data.size <= CHUNK_MAX + 64) { "조각이 너무 큽니다 (${data.size} 바이트)" }
        val id = newId()
        upsert("o", id, JSONObject().put("d", JSONObject().put("bytesValue", Base64.getEncoder().encodeToString(data))).put("t", now()))
        return id
    }

    override fun createOrphanCommitOfBlobs(blobs: Map<String, String>, message: String): String {
        val id = newId()
        val files = JSONObject()
        for ((n, s) in blobs) files.put(n, JSONObject().put("stringValue", s))
        upsert("c", id, JSONObject().put("f", JSONObject().put("mapValue", JSONObject().put("fields", files)))
            .put("t", now()).put("m", JSONObject().put("stringValue", message.take(200))))
        return id
    }

    override fun createBranch(branch: String, sha: String) {
        val old = refShaFresh(branch)
        upsert("r", rid(branch), JSONObject().put("n", JSONObject().put("stringValue", branch))
            .put("c", JSONObject().put("stringValue", sha)).put("t", now()))
        bump(branch)
        if (old != null && old != sha) collect(old)
    }

    override fun replaceBranch(branch: String, sha: String) = createBranch(branch, sha)

    override fun deleteBranch(branch: String) {
        val old = refShaFresh(branch) ?: return
        fs("DELETE", docPath("r", rid(branch)))
        bump(branch)
        collect(old)
    }

    /** 이름표가 없어진 묶음과 그 조각들을 지운다 (다른 이름표가 같은 묶음을 가리키면 남긴다). 실패하면 PC 청소가 하루 뒤 지운다 */
    private fun collect(sha: String) {
        try {
            if (queryRefs(filter("c", "EQUAL", sha), false, 1).isNotEmpty()) return
            val files = try { commitFiles(sha).values } catch (e: GitHubApi.ApiError) { emptyList() }
            commit((files.map { fullName("o", it) } + fullName("c", sha)).map { JSONObject().put("delete", it) })
        } catch (e: Exception) {
            Log.w("FireStore", "collect $sha", e)
        }
    }

    // ── 연결 코드 (PC relay.pair 와 짝) ──
    fun pairGet(pid: String): ByteArray? {
        val r = fs("GET", "/p/$pid", ok = setOf(200, 404))
        if (r.code != 200) return null
        val f = JSONObject(r.body.toString(Charsets.UTF_8)).getJSONObject("fields")
        return Base64.getDecoder().decode(f.getJSONObject("d").getString("bytesValue"))
    }

    fun pairDelete(pid: String) { fs("DELETE", "/p/$pid") }

    companion object {
        const val CHUNK_MAX = 1_000_000
        private val RNG = SecureRandom()
        private fun hex(n: Int) = ByteArray(n).also { RNG.nextBytes(it) }.joinToString("") { "%02x".format(it) }
        fun newId() = "F-" + hex(16)
        fun rid(branch: String) = branch.replace('/', '~')
        private fun now() = JSONObject().put("integerValue", System.currentTimeMillis().toString())

        /** relay/<tv>/<줄>/… → (tv 키, 줄). Realtime DB 경로에 못 쓰는 '.' 은 ',' 로 */
        fun lane(branch: String): Pair<String, String>? {
            val p = branch.split('/')
            return if (p.size >= 3 && p[0] == "relay" && p[1].isNotEmpty() && p[1] != "pair" && p[2].isNotEmpty())
                p[1].replace('.', ',') to p[2] else null
        }

        fun tvKey(tv: String) = tv.replace('.', ',')

        /** 암호키 → 상자 이름 (43자) */
        fun boxOf(keyB64: String): String {
            val mac = Mac.getInstance("HmacSHA256")
            mac.init(SecretKeySpec(RelayCrypto.decodeKey(keyB64), "HmacSHA256"))
            return Base64.getUrlEncoder().withoutPadding().encodeToString(mac.doFinal("tvrelay-box-v1".toByteArray(Charsets.US_ASCII)))
        }
    }
}

/** Firebase 주소. 디버그 앱만 설정(fb_ep JSON)으로 바꿀 수 있다 — 에뮬레이터 시험용 */
object FireConfig {
    const val API_KEY = "AIzaSyBb-aRImF_-Pl537l0f5MZAUJpUROQPZUI"   // 웹 앱 설정값 (비밀 아님 — 접근은 보안 규칙·익명 로그인·상자 이름으로 막는다)
    const val PROJECT = "tv-dash-8fe20"
    const val DB_URL = "https://tv-dash-8fe20-default-rtdb.asia-southeast1.firebasedatabase.app"

    data class Ep(val auth: String, val token: String, val fs: String, val db: String, val ns: String, val project: String, val key: String)

    val DEFAULT = Ep("https://identitytoolkit.googleapis.com", "https://securetoken.googleapis.com", "https://firestore.googleapis.com",
        DB_URL, "", PROJECT, API_KEY)

    fun ep(): Ep {
        if (!com.seyoungjo.tvdashboard.BuildConfig.DEBUG) return DEFAULT
        val s = try { AppSettings.prefs.getString("fb_ep", null) } catch (e: Exception) { null } ?: return DEFAULT
        return try {
            val o = JSONObject(s)
            Ep(o.optString("auth", DEFAULT.auth), o.optString("token", DEFAULT.token), o.optString("fs", DEFAULT.fs),
                o.optString("db", DEFAULT.db), o.optString("ns", ""), o.optString("project", DEFAULT.project), o.optString("key", DEFAULT.key))
        } catch (e: Exception) { DEFAULT }
    }
}

/** 익명 로그인 토큰 (1시간). 새로 고침 토큰은 앱 설정에 두고 다시 쓴다 (실행할 때마다 익명 사용자를 새로 만들지 않게) */
class FireAuth private constructor(private val ep: FireConfig.Ep) {
    private var idToken = ""
    private var exp = 0L
    private val prefKey = "fb_refresh_" + ep.project

    @Synchronized
    fun token(force: Boolean = false): String {
        if (!force && idToken.isNotEmpty() && System.currentTimeMillis() < exp - 120_000) return idToken
        val refresh = try { AppSettings.prefs.getString(prefKey, "") ?: "" } catch (e: Exception) { "" }
        if (refresh.isNotEmpty()) {
            val r = FireHttp.call("POST", "${ep.token}/v1/token?key=${ep.key}",
                ("grant_type=refresh_token&refresh_token=" + URLEncoder.encode(refresh, "UTF-8")).toByteArray(),
                mapOf("Content-Type" to "application/x-www-form-urlencoded"))
            if (r.code == 200) {
                val o = JSONObject(r.body.toString(Charsets.UTF_8))
                set(o.getString("id_token"), o.optString("refresh_token", refresh), o.optString("expires_in", "3600"))
                return idToken
            }
            if (r.code in 400..499) save("")                  // 지워진 익명 사용자 — 새로 로그인
            else throw GitHubApi.ApiError(r.code, "Firebase 로그인(새로 고침) 오류 ${r.code}")
        }
        val r = FireHttp.call("POST", "${ep.auth}/v1/accounts:signUp?key=${ep.key}", "{\"returnSecureToken\":true}".toByteArray())
        if (r.code != 200) throw GitHubApi.ApiError(r.code, "Firebase 익명 로그인 실패 (${r.code}) ${FireHttp.message(r.body)}")
        val o = JSONObject(r.body.toString(Charsets.UTF_8))
        set(o.getString("idToken"), o.getString("refreshToken"), o.optString("expiresIn", "3600"))
        return idToken
    }

    private fun set(tok: String, refresh: String, expiresIn: String) {
        idToken = tok
        exp = System.currentTimeMillis() + (expiresIn.toLongOrNull() ?: 3600) * 1000
        save(refresh)
    }

    private fun save(refresh: String) {
        try { AppSettings.prefs.edit().putString(prefKey, refresh).apply() } catch (_: Exception) {}
    }

    companion object {
        private val all = ConcurrentHashMap<FireConfig.Ep, FireAuth>()
        fun of(ep: FireConfig.Ep): FireAuth = all.getOrPut(ep) { FireAuth(ep) }
    }
}

/** HTTP (연결 재사용 — 스트림을 끝까지 읽고 닫으면 다음 요청이 같은 연결을 쓴다) */
object FireHttp {
    class Resp(val code: Int, val body: ByteArray)

    fun call(method: String, url: String, body: ByteArray? = null, headers: Map<String, String> = emptyMap(), readTimeoutMs: Int = 60_000): Resp {
        val c = URL(url).openConnection() as HttpURLConnection
        c.requestMethod = method
        c.connectTimeout = 15_000
        c.readTimeout = readTimeoutMs
        c.setRequestProperty("User-Agent", "tv-dashboard-relay")
        for ((k, v) in headers) c.setRequestProperty(k, v)
        if (body != null) {
            c.doOutput = true
            if (!headers.containsKey("Content-Type")) c.setRequestProperty("Content-Type", "application/json")
            c.setFixedLengthStreamingMode(body.size)
            c.outputStream.use { it.write(body) }
        }
        val code = c.responseCode
        val stream = if (code >= 400) c.errorStream else c.inputStream
        val out = ByteArrayOutputStream()
        stream?.use { it.copyTo(out) }
        return Resp(code, out.toByteArray())
    }

    fun message(body: ByteArray): String = try {
        val t = body.toString(Charsets.UTF_8).trim()
        val o = if (t.startsWith("[")) JSONArray(t).getJSONObject(0) else JSONObject(t)
        val e = o.opt("error")
        (if (e is JSONObject) e.optString("message") else e?.toString() ?: "").take(160)
    } catch (e: Exception) { body.toString(Charsets.UTF_8).take(80) }
}

/**
 * 종 듣기 (Realtime DB 실시간 스트림, b/<상자>/v/<tv>). 값이 바뀌면 onChange (RelayWorker.kick) — PC 가 보내면 1~2초 안에 가져간다.
 * 듣고 있는 동안에는 목록 확인에 Realtime DB 읽기도 하지 않는다. 끊기면 15초 뒤 다시 연결하고, 그동안은 주기마다 한 번 읽는다.
 */
class FireBell(private val store: String, private val tvk: String, private val ep: FireConfig.Ep, private val onChange: () -> Unit) {
    @Volatile private var running = true
    private val key = "$store/$tvk"

    fun start(): FireBell {
        Thread({ loop() }, "relay-bell").apply { isDaemon = true; start() }
        return this
    }

    fun stop() { running = false; state.remove(key) }

    private fun loop() {
        val auth = FireAuth.of(ep)
        var force = false
        while (running) {
            try {
                val url = "${ep.db.trimEnd('/')}/b/$store/v/$tvk.json?auth=" + URLEncoder.encode(auth.token(force), "UTF-8") +
                    (if (ep.ns.isNotEmpty()) "&ns=${ep.ns}" else "")
                force = false
                val c = URL(url).openConnection() as HttpURLConnection
                c.connectTimeout = 15_000
                c.readTimeout = 90_000                             // 서버가 30초 남짓마다 keep-alive 를 보낸다
                c.setRequestProperty("Accept", "text/event-stream")
                try {
                    if (c.responseCode == 401) { force = true; continue }
                    if (c.responseCode != 200) throw java.io.IOException("bell ${c.responseCode}")
                    BufferedReader(InputStreamReader(c.inputStream, Charsets.UTF_8)).use { r ->
                        var event = ""
                        while (running) {
                            val line = r.readLine() ?: break
                            when {
                                line.startsWith("event:") -> event = line.substring(6).trim()
                                line.startsWith("data:") -> if (handle(event, line.substring(5).trim())) { force = true; return@use }
                            }
                        }
                    }
                } finally {
                    c.disconnect()
                }
            } catch (e: Exception) {
                Log.w("FireBell", "bell: ${e.message}")
            }
            state.remove(key)
            if (running) try { Thread.sleep(15_000) } catch (_: InterruptedException) {}
        }
    }

    /** 돌려주는 값: 토큰을 새로 받아 다시 연결해야 하면 true */
    private fun handle(event: String, data: String): Boolean {
        val now = System.currentTimeMillis()
        when (event) {
            "put", "patch" -> {
                val o = try { JSONObject(data) } catch (e: Exception) { return false }
                val path = o.optString("path", "/").trim('/')
                val cur = state[key]?.second?.let { JSONObject(it.toString()) } ?: JSONObject()
                val d = o.opt("data")
                val next = if (path.isEmpty()) {
                    if (event == "put") (d as? JSONObject) ?: JSONObject()
                    else cur.also { m -> (d as? JSONObject)?.let { p -> p.keys().forEach { k -> m.put(k, p.get(k)) } } }
                } else {
                    cur.also { m -> if (d == null || d == JSONObject.NULL) m.remove(path.substringBefore('/')) else m.put(path.substringBefore('/'), d) }
                }
                state[key] = now to next
                onChange()
            }
            "keep-alive" -> state[key]?.let { state[key] = now to it.second }
            "cancel", "auth_revoked" -> return true
        }
        return false
    }

    companion object {
        private val state = ConcurrentHashMap<String, Pair<Long, JSONObject>>()

        /** 듣고 있는 종 값 (최근 2분 안에 소식이 있었을 때만) */
        fun live(key: String): JSONObject? {
            val s = state[key] ?: return null
            return if (System.currentTimeMillis() - s.first < 120_000) s.second else null
        }
    }
}
