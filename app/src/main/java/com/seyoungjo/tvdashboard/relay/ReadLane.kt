package com.seyoungjo.tvdashboard.relay

import org.json.JSONArray

/**
 * 받기 줄 (relay/<tv>/get/<id>): PC 가 TV 의 파일을 받아 가는 읽기 작업만 따로 처리한다.
 * TV 가 파일을 GitHub 에 올리는 일은 느려서(수 MB 에 몇 분), 업로드·삭제와 같은 줄에 두면 뒤에 보낸 것이 그만큼 기다렸다.
 * 바꾸는 작업이 이 줄에 오면 처리하지 않는다 — 바꾸는 작업은 보낸 순서가 지켜져야 하므로 업로드 줄(job)에서만.
 */
object ReadLane {
    val READ_OPS = setOf("get", "list", "ping")

    fun onlyReads(ops: JSONArray): Boolean =
        (0 until ops.length()).all { ops.optJSONObject(it)?.optString("op") in READ_OPS }
}
