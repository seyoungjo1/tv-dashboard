package com.seyoungjo.tvdashboard.relay

import android.content.Context
import android.util.Log
import com.seyoungjo.tvdashboard.data.AppEvent
import com.seyoungjo.tvdashboard.data.AppSettings
import com.seyoungjo.tvdashboard.data.ChangeBus
import com.seyoungjo.tvdashboard.data.FileOps
import com.seyoungjo.tvdashboard.update.UpdateManager
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.UUID

/**
 * 원격 중계 루프 (ServerService 안에서 상주). 블루투스(BtServer)로 받은 작업도 process/processUpload 로 같이 처리한다.
 * interval 초마다 GitHub 중계 레포의 relay/<tv>/job/… 를 확인 → 암호를 풀어 TV 자료 폴더에 반영 → 결과 올림 → 작업 브랜치 삭제.
 * 자료 폴더가 바뀌면(또는 5분마다) 파일 목록·상태를 relay/<tv>/state 로 올린다.
 * 인터넷이 끊기거나 GitHub 이 안 되면 조용히 다음 주기에 다시 시도한다 (TV 화면에는 영향 없음).
 */
object RelayWorker {
    private const val TAG = "RelayWorker"
    private const val HEARTBEAT_MS = 5 * 60_000L
    private const val CLEANUP_MS = 10 * 60_000L
    private const val RESULT_MAX_AGE_MS = 60 * 60_000L
    private const val GET_MAX = 8L * 1024 * 1024         // 직원 도구 읽기(공지 · JSON 양식) 최대 크기

    @Volatile var status: String = "꺼짐"
        private set
    @Volatile var lastSync: Long = 0
        private set

    private val lock = Object()
    @Volatile private var thread: Thread? = null
    @Volatile private var kicked = false
    private var client: RelayClient? = null
    private var clientKey = ""
    private var lastState = ""
    private var lastStateAt = 0L
    private var lastCleanup = 0L
    @Volatile private var stateDirty = true
    private val busListener: (AppEvent) -> Unit = { if (it is AppEvent.Changed || it is AppEvent.SettingsChanged) stateDirty = true }

    // 받기 줄 (PC 가 TV 파일을 받아 가는 읽기 작업 relay/<tv>/get/…): 업로드·삭제 줄과 따로 돈다
    private val getLock = Object()
    @Volatile private var getThread: Thread? = null
    @Volatile private var getKicked = false
    private var getClient: RelayClient? = null
    private var getClientKey = ""
    @Volatile var getStatus: String = ""
        private set

    fun start(ctx: Context) {
        val app = ctx.applicationContext
        if (thread?.isAlive != true) {
            ChangeBus.add(busListener)
            thread = Thread({ loop(app) }, "relay").apply { isDaemon = true; start() }
        }
        if (getThread?.isAlive != true) {
            getThread = Thread({ getLoop(app) }, "relay-get").apply { isDaemon = true; start() }
        }
    }

    /** 설정이 바뀌었을 때 바로 한 번 돌게 한다 */
    fun kick() {
        synchronized(lock) { kicked = true; lock.notifyAll() }
        synchronized(getLock) { getKicked = true; getLock.notifyAll() }
    }

    private fun getLoop(ctx: Context) {
        while (true) {
            var wait = 30_000L
            try {
                if (RelaySettings.enabled && !RelaySettings.btOnly && RelaySettings.configured) {
                    val sig = RelaySettings.repo + "|" + RelaySettings.tv + "|" + RelaySettings.key + "|" + RelaySettings.token
                    if (getClient == null || sig != getClientKey) {
                        getClient = RelayClient(GitHubApi(RelaySettings.repo, RelaySettings.token), RelayCrypto(RelaySettings.key), RelaySettings.tv)
                        getClientKey = sig
                    }
                    val c = getClient!!
                    val ops = FileOps(ctx)
                    for (job in c.pendingGets()) {
                        getStatus = "받기 작업 처리 중 (${job.id})"
                        process(ctx, c, ops, job, readOnly = true)
                    }
                    getStatus = ""
                    wait = RelaySettings.intervalSec * 1000L
                }
            } catch (e: java.io.IOException) {
                getStatus = "받기: 인터넷 연결 기다리는 중 (${e.message ?: e.javaClass.simpleName})"
                Log.w(TAG, "get lane: network down", e)
                getClient = null
                wait = 15_000L
            } catch (e: Throwable) {
                getStatus = "받기 오류: ${e.message ?: e.javaClass.simpleName}"
                Log.w(TAG, "get lane failed", e)
                getClient = null
                wait = maxOf(RelaySettings.intervalSec * 1000L, 30_000L)
            }
            synchronized(getLock) {
                if (!getKicked) try { getLock.wait(wait) } catch (_: InterruptedException) {}
                getKicked = false
            }
        }
    }

    private fun loop(ctx: Context) {
        while (true) {
            var wait = 30_000L
            try {
                if (!RelaySettings.enabled) status = "꺼짐"
                else if (RelaySettings.btOnly) {
                    // 블루투스로만 연결된 TV: GitHub 는 찾지 않는다 (GitHub 를 쓰려면 '원격 연결 초기화' 후 연결 코드로)
                    status = "블루투스 전용 — GitHub 중계는 쓰지 않음 (TV 이름 ${RelaySettings.tv})"
                    wait = 300_000L
                }
                else if (!RelaySettings.configured) {
                    // 아직 연결 전: PC 프로그램에 연결 코드를 넣으면 레포에서 연결 정보를 스스로 받아 온다
                    status = "연결 대기 — PC 프로그램에 연결 코드 ${Pairing.code} 입력"
                    if (Pairing.pollOnce(RelaySettings.repo)) {
                        status = "연결됨 — 첫 동기화 중"
                        wait = 500L
                    } else wait = 15_000L
                } else {
                    cycle(ctx)
                    wait = RelaySettings.intervalSec * 1000L
                }
            } catch (e: java.io.IOException) {
                // 인터넷이 끊김 — 받던 작업은 GitHub 에 그대로 있으니 연결될 때까지 15초마다 다시 해 본다
                status = "인터넷 연결 기다리는 중 (${e.message ?: e.javaClass.simpleName})"
                Log.w(TAG, "network down, waiting", e)
                client = null
                wait = 15_000L
            } catch (e: Throwable) {
                status = "오류: ${e.message ?: e.javaClass.simpleName}"
                Log.w(TAG, "cycle failed", e)
                client = null
                wait = maxOf(RelaySettings.intervalSec * 1000L, 30_000L)
            }
            synchronized(lock) {
                if (!kicked) try { lock.wait(wait) } catch (_: InterruptedException) {}
                kicked = false
            }
        }
    }

    private fun clientFor(): RelayClient {
        val sig = RelaySettings.repo + "|" + RelaySettings.tv + "|" + RelaySettings.key + "|" + RelaySettings.token
        if (client == null || sig != clientKey) {
            client = RelayClient(
                GitHubApi(RelaySettings.repo, RelaySettings.token), RelayCrypto(RelaySettings.key), RelaySettings.tv
            )
            clientKey = sig
            lastState = ""
        }
        return client!!
    }

    private fun cycle(ctx: Context) {
        val c = clientFor()
        val ops = FileOps(ctx)
        // 작업 하나가 실패해도 파일 목록(상태)은 올린다 — 예전에는 여기서 멈춰 PC 에는 TV 가 꺼진 것처럼 보였다
        var err: Throwable? = null
        try {
            for (job in c.pendingJobs()) process(ctx, c, ops, job)
            for (up in c.pendingUploads()) processUpload(ctx, c, ops, up)
        } catch (e: Throwable) {
            err = e
        }
        val now = System.currentTimeMillis()
        try {
            if (stateDirty || now - lastStateAt > HEARTBEAT_MS) publishState(ctx, c, ops)
        } catch (e: Throwable) {
            if (err == null) throw e
        }
        err?.let { throw it }
        if (now - lastCleanup > CLEANUP_MS) {
            lastCleanup = now
            c.cleanup(RESULT_MAX_AGE_MS)
        }
        lastSync = now
        status = "연결됨 (${RelaySettings.repo} · ${RelaySettings.tv})"
    }

    /** PC 화면이 보는 TV 상태 (GitHub 상태 브랜치 · 블루투스 state 작업 공통) */
    fun stateJson(ctx: Context, ops: FileOps, withTree: Boolean = true): JSONObject = JSONObject()
        .put("status", ops.status())
        .put("menu", ops.menu())
        .put("settings", AppSettings.remoteJson())
        .apply { if (withTree) put("tree", ops.tree()) }
        .put("grants", grantsJson(ops))
        .put("bt", BtServer.json(ctx))
        .put("caps", JSONArray().put("get-lane"))           // PC 에 알림: 받기 작업은 relay/<tv>/get/ 으로 보내면 업로드 줄과 따로 처리한다

    private val indexLock = Any()

    /**
     * 파일 목록 갱신시간 장부(앱 전용 폴더 bt-index.json)를 지금 목록으로 맞추고, PC 가 가진 (id, gen) 이후로 바뀐 것만 돌려준다.
     * 블루투스처럼 느린 길에서 목록 전체를 매번 보내지 않으려고 쓴다 (TreeIndex 참고).
     */
    fun indexSince(ctx: Context, ops: FileOps, id: String?, gen: Long): JSONObject = synchronized(indexLock) {
        val f = File(ctx.filesDir, "bt-index.json")
        val old = try { if (f.isFile) JSONObject(f.readText(Charsets.UTF_8)) else null } catch (e: Exception) { null }
        val idx = TreeIndex.update(old, ops.tree(), System.currentTimeMillis())
        if (idx !== old) {
            val tmp = File(ctx.filesDir, "bt-index.json.tmp")
            tmp.writeText(idx.toString(), Charsets.UTF_8)
            if (!tmp.renameTo(f)) { f.delete(); tmp.renameTo(f) }
        }
        TreeIndex.since(idx, id, gen)
    }

    private fun publishState(ctx: Context, c: RelayClient, ops: FileOps) {
        stateDirty = false
        val body = stateJson(ctx, ops)
        val sig = body.toString()
        val now = System.currentTimeMillis()
        if (sig == lastState && now - lastStateAt < HEARTBEAT_MS) return
        c.publishState(JSONObject(sig).put("v", 1).put("time", now).put("interval", RelaySettings.intervalSec))
        lastState = sig
        lastStateAt = now
    }

    /** 관리자 화면용 업로드 도구 목록 (키는 넣지 않는다) */
    private fun grantsJson(ops: FileOps): JSONArray {
        val arr = JSONArray()
        for (g in GrantStore.all().values) {
            val used = try { ops.folderUsage(g.folder) } catch (e: Exception) { 0L }
            arr.put(JSONObject().put("gid", g.gid).put("folder", g.folder).put("name", g.name)
                .put("maxBytes", g.maxBytes).put("used", used).put("types", JSONArray(g.types.sorted())))
        }
        return arr
    }

    /**
     * 직원 업로드 도구에서 온 작업. 경로·형식 규칙(GrantPolicy)을 **전부 먼저** 검사하고, 하나라도 어긋나면 아무것도 쓰지 않는다.
     * 용량 제한은 도구(HTML)가 한 번에 30MB 로 막는다. 같은 이름 파일은 덮어쓴다.
     * 결과는 그 도구의 키로 암호화해서 돌려준다 (도구 화면이 읽는다).
     */
    fun processUpload(ctx: Context, c: JobSource, ops: FileOps, up: RelayClient.Job) {
        val grant = GrantStore.get(up.gid ?: "")
        if (grant == null) {                               // 폐기됐거나 모르는 도구 — 풀 수도 없으므로 지운다
            Log.w(TAG, "drop upload ${up.id}: unknown gid ${up.gid}")
            c.deleteJob(up)
            return
        }
        val key = RelayCrypto(grant.key)
        val job = up.copy(key = key)
        val (manifest, files) = try {
            c.open(job)
        } catch (e: SecurityException) {
            Log.w(TAG, "drop upload ${up.id}: ${e.message}")
            c.deleteJob(up)
            return
        }
        val list = manifest.optJSONArray("ops") ?: JSONArray()
        val results = JSONArray()
        var allOk = true
        try {
            val puts = ArrayList<Pair<String, Long>>()
            for (i in 0 until list.length()) {
                val op = list.getJSONObject(i)
                val rel = GrantPolicy.checkPath(grant, op.getString("path"))
                GrantPolicy.checkOp(grant, op.optString("op"), rel)
                puts.add(rel to op.optLong("size", 0))
            }
            for (i in 0 until list.length()) {
                val op = list.getJSONObject(i)
                val kind = op.optString("op")
                val r = JSONObject().put("op", kind).put("path", op.optString("path"))
                try {
                    if (kind == "get") {                   // 공지사항 · JSON 양식 읽기: 글 파일을 결과에 그대로 담는다
                        val f = ops.fileOrNull(puts[i].first)
                        if (f != null && f.length() > GET_MAX) throw FileOps.OpError(413, "파일이 너무 큽니다 (${GET_MAX / 1048576}MB 까지 읽을 수 있습니다).")
                        r.put("text", f?.readText(Charsets.UTF_8) ?: "").put("exists", f != null)
                    } else {
                        runOp(ctx, c, ops, job, files, op.put("path", puts[i].first).put("overwrite", true), r, ArrayList())
                    }
                    r.put("ok", true)
                } catch (e: FileOps.OpError) {
                    allOk = false; r.put("ok", false).put("error", e.message)
                } catch (e: GitHubApi.ApiError) {
                    throw e
                } catch (e: java.io.IOException) {
                    throw e                                   // 인터넷 끊김: 작업을 실패로 적지 않고 남겨 두었다가 연결되면 다시
                } catch (e: Exception) {
                    allOk = false; r.put("ok", false).put("error", e.message ?: e.javaClass.simpleName)
                }
                results.put(r)
            }
        } catch (e: GrantPolicy.Denied) {
            allOk = false
            results.put(JSONObject().put("op", "put").put("ok", false).put("error", e.message))
        }
        val wrote = (0 until list.length()).any { list.getJSONObject(it).optString("op") == "put" }
        val result = JSONObject().put("v", 1).put("id", job.id).put("ok", allOk).put("results", results)
            .put("folder", grant.folder).put("maxBytes", grant.maxBytes)
            .put("used", ops.folderUsage(grant.folder)).put("files", ops.filesIn(grant.folder))
            .put("time", System.currentTimeMillis())
        c.writeResult(job.id, result, key = key)
        c.deleteJob(up)
        if (wrote) stateDirty = true
        Log.i(TAG, "upload ${job.id} via ${grant.folder} ok=$allOk")
    }

    /**
     * 작업 하나 처리. 시작 횟수를 먼저 적고(JobGuard), 여러 번 시작해도 끝내지 못한 작업은 실패 결과를 남기고 지운다
     * → 맨 앞 작업 하나 때문에 뒤에 보낸 작업(삭제 등)이 전부 멈추지 않는다.
     */
    fun process(ctx: Context, c: JobSource, ops: FileOps, job: RelayClient.Job, readOnly: Boolean = false) {
        val guard = JobGuard.of(ctx)
        val tries = guard.begin(job.id)
        if (guard.exhausted(tries)) {
            val why = guard.lastError(job.id).ifEmpty { "처리 중 앱이 멈춤" }
            Log.w(TAG, "skip job ${job.id} after ${tries - 1} tries: $why")
            val result = JSONObject().put("v", 1).put("id", job.id).put("ok", false).put("time", System.currentTimeMillis())
                .put("results", JSONArray().put(JSONObject().put("op", "job").put("path", "").put("ok", false).put("status", 500)
                    .put("error", "TV 가 이 작업을 ${tries - 1}번 처리하지 못해 건너뛰었습니다 ($why) — 필요하면 다시 보내세요")))
            c.writeResult(job.id, result)
            c.deleteJob(job)
            guard.done(job.id)
            stateDirty = true
            return
        }
        try {
            processOnce(ctx, c, ops, job, readOnly)
            guard.done(job.id)
        } catch (e: Throwable) {
            guard.failed(job.id, e)
            throw e
        }
    }

    private fun processOnce(ctx: Context, c: JobSource, ops: FileOps, job: RelayClient.Job, readOnly: Boolean = false) {
        val (manifest, files) = try {
            c.open(job)
        } catch (e: SecurityException) {
            // 키가 다른(다른 PC 의) 작업 — 풀 수 없으므로 지운다
            Log.w(TAG, "drop job ${job.id}: ${e.message}")
            c.deleteJob(job)
            return
        }
        val results = JSONArray()
        val attachments = ArrayList<Pair<JSONObject, File>>()
        var allOk = true
        val list = manifest.optJSONArray("ops") ?: JSONArray()
        if (readOnly && !ReadLane.onlyReads(list)) {
            // 받기 줄에는 읽기만 — 바꾸는 작업은 업로드 줄(job)로 보내야 순서가 지켜진다
            c.writeResult(job.id, JSONObject().put("v", 1).put("id", job.id).put("ok", false).put("time", System.currentTimeMillis())
                .put("results", JSONArray().put(JSONObject().put("op", "job").put("path", "").put("ok", false).put("status", 400)
                    .put("error", "받기 줄(get)에는 읽기 작업만 보낼 수 있습니다"))))
            c.deleteJob(job)
            return
        }
        for (i in 0 until list.length()) {
            val op = list.getJSONObject(i)
            val r = JSONObject().put("op", op.optString("op")).put("path", op.optString("path"))
            try {
                runOp(ctx, c, ops, job, files, op, r, attachments)
                r.put("ok", true)
            } catch (e: FileOps.OpError) {
                allOk = false; r.put("ok", false).put("status", e.status).put("error", e.message)
            } catch (e: IllegalArgumentException) {
                allOk = false; r.put("ok", false).put("status", 400).put("error", e.message)
            } catch (e: SecurityException) {
                allOk = false; r.put("ok", false).put("status", 400).put("error", e.message)
            } catch (e: GitHubApi.ApiError) {
                throw e                                       // 네트워크 문제는 작업을 남겨 두고 다음 주기에 다시
            } catch (e: java.io.IOException) {
                throw e                                       // 인터넷 끊김(unexpected end of stream 등): 실패로 적지 않고, 연결되면 이어서 받는다
            } catch (e: Exception) {
                allOk = false; r.put("ok", false).put("status", 500).put("error", "${e.javaClass.simpleName}: ${e.message}")
            }
            results.put(r)
        }
        val result = JSONObject().put("v", 1).put("id", job.id).put("ok", allOk).put("results", results)
            .put("time", System.currentTimeMillis())
        try {
            c.writeResult(job.id, result, attachments)
        } finally {
            attachments.forEach { it.second.takeIf { f -> f.name.startsWith("get-") }?.delete() }
        }
        c.deleteJob(job)
        if (!readOnly) stateDirty = true
        Log.i(TAG, "job ${job.id} done ok=$allOk (${list.length()} ops${if (readOnly) ", 받기 줄" else ""})")
    }

    private fun runOp(
        ctx: Context, c: JobSource, ops: FileOps, job: RelayClient.Job, files: Map<String, String>,
        op: JSONObject, r: JSONObject, attachments: MutableList<Pair<JSONObject, File>>,
    ) {
        when (op.getString("op")) {
            "put" -> {
                val size = op.optLong("size", 0)
                ops.checkPut(op.getString("path"), op.optBoolean("overwrite", true), size)
                val tmp = ops.newTmp()
                try {
                    val (n, sha) = FileOutputStream(tmp).use { out ->
                        c.readChunks(job, files, op.optJSONArray("chunks") ?: JSONArray(), out).also { out.fd.sync() }
                    }
                    if (n != size || !sha.equals(op.optString("sha256"), true)) throw FileOps.OpError(400, "받은 파일이 손상되었습니다.")
                    r.put("path", ops.commitTmp(tmp, op.getString("path"), op.optBoolean("overwrite", true), sha, known = sha))
                    r.put("size", n)
                } finally {
                    if (tmp.exists()) tmp.delete()
                }
            }
            "mkdir" -> r.put("path", ops.mkdir(op.getString("path")))
            "delete" -> ops.delete(op.getString("path"), op.optBoolean("recursive", false))
            "rename" -> r.put("path", ops.rename(op.getString("path"), op.getString("to")))
            "sample" -> r.put("path", ops.sample(op.getString("path")))
            "settings" -> {
                AppSettings.applyRemote(op.getJSONObject("values"))
                r.put("settings", AppSettings.remoteJson())
            }
            "reload" -> ChangeBus.post(AppEvent.Reload)
            "grant" -> {                                    // 직원 업로드 도구 등록 (관리자 PC 에서만)
                val g = GrantStore.put(op)
                ops.mkdir(g.folder)
                r.put("gid", g.gid).put("folder", g.folder).put("maxBytes", g.maxBytes)
            }
            "revoke" -> GrantStore.remove(op.getString("gid"))
            "ping" -> r.put("status", ops.status())
            "list" -> r.put("tree", ops.tree())
            "state" -> {
                // gen 을 주면(블루투스 PC) 목록은 장부에서 바뀐 것만, 아니면 목록 전체
                val st = if (op.has("gen")) stateJson(ctx, ops, withTree = false)
                    .put("index", indexSince(ctx, ops, op.optString("id", "").ifEmpty { null }, op.optLong("gen", 0)))
                else stateJson(ctx, ops)
                r.put("state", st.put("v", 1).put("time", System.currentTimeMillis()).put("interval", RelaySettings.intervalSec))
            }
            "index" -> r.put("index", indexSince(ctx, ops, op.optString("id", "").ifEmpty { null }, op.optLong("gen", 0)))
            "get" -> {
                val src = ops.file(op.getString("path"))
                // 보내는 동안 파일이 바뀌어도 섞이지 않도록 복사본에서 보낸다
                ops.ensureSpace(ctx.cacheDir, src.length())
                val copy = File(ctx.cacheDir, "get-" + UUID.randomUUID())
                try {
                    src.copyTo(copy, overwrite = true)
                } catch (e: java.io.IOException) {      // TV 안에서 읽기 실패 — 인터넷 끊김으로 보고 계속 다시 하지 않게 이 파일만 실패로
                    copy.delete()
                    throw FileOps.OpError(500, "파일을 읽지 못했습니다: ${e.message}")
                }
                r.put("name", src.name)
                attachments.add(r to copy)
            }
            "apk" -> {
                val dir = UpdateManager.updateDir(ctx)
                val size = op.optLong("size", 0)
                ops.ensureSpace(dir, size)
                val tmp = File(dir, "relay-" + UUID.randomUUID() + ".part")
                try {
                    val (n, sha) = FileOutputStream(tmp).use { out ->
                        c.readChunks(job, files, op.optJSONArray("chunks") ?: JSONArray(), out).also { out.fd.sync() }
                    }
                    if (n != size || !sha.equals(op.optString("sha256"), true)) throw FileOps.OpError(400, "받은 APK 가 손상되었습니다.")
                    val meta = ops.acceptApk(tmp)
                    r.put("versionName", meta.versionName).put("versionCode", meta.versionCode)
                        .put("message", "TV 화면에 설치 확인 창이 표시됩니다. TV 에서 '설치'를 눌러야 업데이트됩니다.")
                } finally {
                    if (tmp.exists()) tmp.delete()
                }
            }
            else -> throw IllegalArgumentException("알 수 없는 작업: ${op.optString("op")}")
        }
    }
}
