package com.seyoungjo.tvdashboard.relay

import org.json.JSONObject

/**
 * 막힌 작업 건너뛰기.
 * TV 는 작업을 보낸 순서대로 처리한다. 예전에는 한 작업이 계속 실패(앱 오류·메모리 부족·읽기 실패 등)하면
 * 그 자리에서 멈춰 뒤에 보낸 삭제·올리기가 영원히 반영되지 않았다.
 * 이제 작업마다 '시작한 횟수'를 처리 **전에** 적어 두고(앱이 죽어도 남는다), MAX_TRIES 번 시작해도 끝내지 못한 작업은
 * 실패 결과를 남기고 지운 뒤 다음 작업으로 넘어간다.
 *
 * store: 작업 id → {"n": 시작 횟수, "e": 마지막 오류, "t": 처음 시작 시각} 을 담은 JSON 문자열을 읽고 쓰는 곳
 * (앱에서는 SharedPreferences, 시험에서는 메모리).
 */
class JobGuard(private val load: () -> String?, private val save: (String) -> Unit) {

    private fun read(): JSONObject = try { JSONObject(load() ?: "{}") } catch (e: Exception) { JSONObject() }

    /** 작업을 시작한다 — 이번이 몇 번째 시작인지 돌려준다 (1 = 처음) */
    @Synchronized
    fun begin(id: String, now: Long = System.currentTimeMillis()): Int {
        val all = read()
        // 하루 넘은 기록은 정리 (지워진 작업)
        all.keys().asSequence().toList().forEach { k -> if (now - (all.optJSONObject(k)?.optLong("t") ?: 0L) > DAY_MS) all.remove(k) }
        val e = all.optJSONObject(id) ?: JSONObject().put("n", 0).put("t", now)
        val n = e.optInt("n") + 1
        all.put(id, e.put("n", n))
        save(all.toString())
        return n
    }

    @Synchronized
    fun failed(id: String, error: Throwable) {
        val all = read()
        val e = all.optJSONObject(id) ?: return
        all.put(id, e.put("e", (error.message ?: error.javaClass.simpleName).take(300)))
        save(all.toString())
    }

    /** 이번 시작은 세지 않는다 — GitHub · 인터넷 문제로 실패한 것은 작업 탓이 아니므로 건너뛰지 않고 될 때까지 다시 한다 */
    @Synchronized
    fun undo(id: String, error: Throwable) {
        val all = read()
        val e = all.optJSONObject(id) ?: return
        all.put(id, e.put("n", maxOf(0, e.optInt("n") - 1)).put("e", (error.message ?: error.javaClass.simpleName).take(300)))
        save(all.toString())
    }

    @Synchronized
    fun done(id: String) {
        val all = read()
        if (all.has(id)) { all.remove(id); save(all.toString()) }
    }

    @Synchronized
    fun lastError(id: String): String = read().optJSONObject(id)?.optString("e", "").orEmpty()

    /** tries 번째 시작이면 건너뛸 때인가 */
    fun exhausted(tries: Int) = tries > MAX_TRIES

    companion object {
        const val MAX_TRIES = 3
        private const val DAY_MS = 24 * 60 * 60_000L

        @Volatile private var shared: JobGuard? = null

        fun of(ctx: android.content.Context): JobGuard = shared ?: synchronized(this) {
            shared ?: run {
                val p = ctx.applicationContext.getSharedPreferences("relay_guard", android.content.Context.MODE_PRIVATE)
                // commit(): 앱이 죽어도 '시작했다' 는 기록이 남아야 같은 작업에서 계속 죽지 않는다
                JobGuard({ p.getString("tries", null) }, { p.edit().putString("tries", it).commit() }).also { shared = it }
            }
        }
    }
}
