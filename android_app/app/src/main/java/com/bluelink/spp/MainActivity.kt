package com.bluelink.spp

import android.Manifest
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.widget.*
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch

/** 极简 UI：选设备 → 选文件 → 发送，显示进度。 */
class MainActivity : AppCompatActivity() {

    private lateinit var deviceSpinner: Spinner
    private lateinit var statusText: TextView
    private lateinit var progressBar: ProgressBar
    private lateinit var sendBtn: Button
    private val devices = mutableListOf<BluetoothDevice>()
    private var selectedUri: Uri? = null
    private var selectedName = ""

    private val pickFile = registerForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri != null) {
            selectedUri = uri
            selectedName = uri.lastPathSegment ?: "file"
            statusText.text = "已选文件: $selectedName"
            sendBtn.isEnabled = true
        }
    }

    private val requestPerm = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { refreshDevices() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(32, 48, 32, 32) }
        val title = TextView(this).apply { text = "BlueLink · 大文件传输"; textSize = 20f }
        statusText = TextView(this).apply { text = "请先在系统蓝牙设置中配对中心电脑"; textSize = 14f; setPadding(0, 16, 0, 16) }
        deviceSpinner = Spinner(this)
        val chooseBtn = Button(this).apply { text = "选择文件 (>20MB)" }
        progressBar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply { max = 100 }
        sendBtn = Button(this).apply { text = "发送"; isEnabled = false }

        chooseBtn.setOnClickListener { pickFile.launch("*/*") }
        sendBtn.setOnClickListener { doSend() }

        root.addView(title); root.addView(statusText); root.addView(deviceSpinner)
        root.addView(chooseBtn); root.addView(progressBar); root.addView(sendBtn)
        setContentView(root)

        requestPermissions()
    }

    private fun requestPermissions() {
        val perms = arrayOf(Manifest.permission.BLUETOOTH_CONNECT)
        if (perms.any { ActivityCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED }) {
            requestPerm.launch(perms)
        } else refreshDevices()
    }

    private fun refreshDevices() {
        devices.clear()
        val adapter = BluetoothAdapter.getDefaultAdapter() ?: return
        if (ActivityCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_CONNECT)
            != PackageManager.PERMISSION_GRANTED) return
        adapter.bondedDevices?.let { devices.addAll(it) }
        val names = devices.map { it.name ?: it.address }
        deviceSpinner.adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item, names)
        statusText.text = if (devices.isEmpty()) "无已配对设备，请先配对中心电脑" else "已发现 ${devices.size} 台配对设备"
    }

    private fun doSend() {
        val dev = devices.getOrNull(deviceSpinner.selectedItemPosition)
        val uri = selectedUri
        if (dev == null || uri == null) { statusText.text = "请选择设备和文件"; return }
        sendBtn.isEnabled = false
        statusText.text = "发送中..."
        lifecycleScope.launch {
            val sender = SppSender(this@MainActivity)
            val result = sender.send(dev, uri, selectedName) { progressBar.progress = it }
            statusText.text = if (result.isSuccess) "发送完成" else "失败: ${result.exceptionOrNull()?.message}"
            sendBtn.isEnabled = true
        }
    }
}
