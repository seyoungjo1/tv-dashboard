package com.seyoungjo.tvdashboard.relay

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Build
import java.io.File
import java.io.FileOutputStream

/**
 * PC 미리보기용으로 그림을 줄여 보낸다 (1.12.1~) — TV 인터넷은 올리는 속도가 느려(초당 수십 KB) 원본 16MB 는 몇 분 걸린다.
 * PC 가 get 작업에 "preview": <긴 변 px> 를 붙였을 때만. [다운로드]·백업은 원본 그대로.
 * 투명한 그림은 WEBP, 아니면 JPEG. 줄여도 원본보다 크면 원본을 보낸다 (null).
 */
object PreviewShrink {
    private val EXTS = setOf("jpg", "jpeg", "png", "webp", "gif", "bmp")
    const val MIN_BYTES = 300L * 1024                  // 이보다 작은 그림은 그대로

    fun shrink(src: File, maxPx: Int, outDir: File): File? {
        if (maxPx < 64 || src.length() < MIN_BYTES || src.extension.lowercase() !in EXTS) return null
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(src.path, bounds)
        val w = bounds.outWidth
        val h = bounds.outHeight
        if (w <= 0 || h <= 0) return null
        var sample = 1
        while (maxOf(w, h) / (sample * 2) >= maxPx) sample *= 2
        val bmp = BitmapFactory.decodeFile(src.path, BitmapFactory.Options().apply { inSampleSize = sample }) ?: return null
        try {
            val scale = minOf(1f, maxPx.toFloat() / maxOf(bmp.width, bmp.height))
            val scaled = if (scale < 1f) Bitmap.createScaledBitmap(bmp, maxOf(1, (bmp.width * scale).toInt()), maxOf(1, (bmp.height * scale).toInt()), true) else bmp
            try {
                val out = File(outDir, "thumb-" + java.util.UUID.randomUUID())
                val fmt = if (scaled.hasAlpha()) {
                    @Suppress("DEPRECATION")
                    if (Build.VERSION.SDK_INT >= 30) Bitmap.CompressFormat.WEBP_LOSSY else Bitmap.CompressFormat.WEBP
                } else Bitmap.CompressFormat.JPEG
                FileOutputStream(out).use { scaled.compress(fmt, 82, it) }
                if (out.length() <= 0 || out.length() >= src.length()) { out.delete(); return null }
                return out
            } finally {
                if (scaled !== bmp) scaled.recycle()
            }
        } finally {
            bmp.recycle()
        }
    }
}
