package com.seyoungjo.tvdashboard.relay

/**
 * 중계 저장소 — 작업·결과를 "브랜치(이름표) → 묶음(커밋) → 조각(blob)" 으로 주고받는다.
 * GitHub 레포(GitHubApi, 1.11 까지)와 Firebase(FireStore, 1.12.0~)가 같은 함수를 갖는다 → RelayClient 는 어느 쪽이든 그대로 쓴다.
 * 오류는 둘 다 GitHubApi.ApiError(코드, 내용) 로 던진다 (재시도·화면 표시 코드가 같게).
 */
interface GitStore {
    /** prefix 로 시작하는 이름표들 (이름 → 묶음 id). 지난번(etag)과 같으면 null */
    fun matchingRefs(prefix: String, etag: String?): Pair<List<Pair<String, String>>, String?>?
    fun refSha(branch: String): String?
    fun commitFiles(commitSha: String): Map<String, String>
    fun blob(sha: String): ByteArray
    fun createBlob(data: ByteArray): String
    fun createOrphanCommit(files: Map<String, ByteArray>, message: String): String =
        createOrphanCommitOfBlobs(files.mapValues { createBlob(it.value) }, message)
    fun createOrphanCommitOfBlobs(blobs: Map<String, String>, message: String): String
    fun createBranch(branch: String, sha: String)
    fun deleteBranch(branch: String)
    fun replaceBranch(branch: String, sha: String)
    /** 화면·로그에 보일 이름 */
    val label: String
    /** 결과(내려받기 파일)를 올리는 중 진행 — PC 화면 막대용. done < 0 이면 끝(지움). GitHub 은 하지 않음 */
    fun progress(tv: String, id: String, done: Long, total: Long) {}
}
