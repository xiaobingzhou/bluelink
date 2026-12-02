package com.bluelink.spp

import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothSocket
import android.content.Context
import android.net.Uri
import java.io.OutputStream
import java.util.UUID
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** 经典蓝牙 SPP 文件发送器。私有协议与 spp_server.py 一致。 */
class SppSender(private val context: Context) {

    companion object {
        private val SPP_UUID: UUID = UUID.fromString("00001101-0000-1000-8000-00805f9b34fb")
        private const val HEADER_LEN = 20
    }

    // 回调：progress 0..100
    suspend fun send(
        device: BluetoothDevice,
        uri: Uri,
        fileName: String,
        onProgress: (Int) -> Unit
    ): Result<Unit> = withContext(Dispatchers.IO) {
        try {
            val socket: BluetoothSocket = device.createRfcommSocketToServiceRecord(SPP_UUID)
            socket.connect()
            val out: OutputStream = socket.outputStream
            val input = socket.inputStream

            val size = context.contentResolver.openFileDescriptor(uri, "r")?.use { it.statSize }
                ?: return@withContext Result.failure(Exception("无法读取文件大小"))
            val nameBytes = fileName.toByteArray(Charsets.UTF_8)

            // 头：BL + 6 位名字长度 + 12 位文件大小 = 20 字节
            val header = buildString {
                append("BL")
                append(nameBytes.size.toString().padStart(6, '0'))
                append(size.toString().padStart(12, '0'))
            }.toByteArray(Charsets.US_ASCII)
            check(header.size == HEADER_LEN)

            out.write(header)
            out.write(nameBytes)
            out.flush()

            // 文件流
            context.contentResolver.openInputStream(uri).use { ins ->
                val buf = ByteArray(65536)
                var total = 0L
                var n: Int
                while (ins!!.read(buf).also { n = it } != -1) {
                    out.write(buf, 0, n)
                    total += n
                    onProgress(((total * 100) / size).toInt().coerceIn(0, 99))
                }
            }
            out.flush()

            // 等 3 字节回执
            val ack = ByteArray(3)
            var off = 0
            while (off < 3) {
                val r = input.read(ack, off, 3 - off)
                if (r <= 0) break
                off += r
            }
            val result = String(ack, 0, off)
            socket.close()
            if (result == "ACK") {
                onProgress(100)
                Result.success(Unit)
            } else {
                Result.failure(Exception("服务端返回: $result"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }
}
