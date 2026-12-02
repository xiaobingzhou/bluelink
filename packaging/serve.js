#!/usr/bin/env node
/**
 * BlueLink 前端 HTTPS 静态服务器（Node 版，零 npm 依赖）。
 * 用于没有 Python 但装了 Node.js 的环境。
 *
 * 用法：node serve.js [端口]       默认 8443
 */

const https = require('https');
const fs = require('fs');
const path = require('path');
const os = require('os');

const ROOT = __dirname;
const DIST = path.join(ROOT, 'dist');
const CERTS = path.join(ROOT, 'certs');
const DEFAULT_PORT = 8443;

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.webmanifest': 'application/manifest+json; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.map': 'application/json',
  '.txt': 'text/plain; charset=utf-8',
};

function localIps() {
  const ips = new Set(['127.0.0.1']);
  const ifaces = os.networkInterfaces();
  for (const name of Object.keys(ifaces)) {
    for (const info of ifaces[name] || []) {
      if (info.family === 'IPv4' && !info.internal) ips.add(info.address);
    }
  }
  return Array.from(ips).sort();
}

function main() {
  if (!fs.existsSync(path.join(DIST, 'index.html'))) {
    console.error('错误：dist/index.html 不存在');
    process.exit(1);
  }
  const certFile = path.join(CERTS, 'cert.pem');
  const keyFile = path.join(CERTS, 'key.pem');
  if (!fs.existsSync(certFile) || !fs.existsSync(keyFile)) {
    console.error('错误：certs/ 下缺少 cert.pem 或 key.pem');
    process.exit(1);
  }

  let port = DEFAULT_PORT;
  if (process.argv[2]) {
    port = parseInt(process.argv[2], 10);
    if (!Number.isInteger(port) || port <= 0 || port > 65535) {
      console.error('端口参数无效: ' + process.argv[2]);
      process.exit(1);
    }
  }

  const server = https.createServer(
    { key: fs.readFileSync(keyFile), cert: fs.readFileSync(certFile) },
    (req, res) => {
      let p;
      try {
        p = decodeURIComponent(new URL(req.url, 'https://localhost').pathname);
      } catch {
        res.writeHead(400); res.end('Bad Request'); return;
      }
      if (p === '/') p = '/index.html';
      const file = path.normalize(path.join(DIST, p));
      if (!file.startsWith(DIST)) {
        res.writeHead(403); res.end('Forbidden'); return;
      }
      fs.readFile(file, (err, data) => {
        if (err) {
          res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
          res.end('Not Found');
          return;
        }
        const ext = path.extname(file).toLowerCase();
        const headers = { 'Content-Type': MIME[ext] || 'application/octet-stream' };
        if (p === '/sw.js' || p === '/registerSW.js') headers['Cache-Control'] = 'no-cache';
        res.writeHead(200, headers);
        res.end(data);
      });
    },
  );

  server.on('error', (e) => {
    if (e.code === 'EADDRINUSE') {
      console.error(`端口 ${port} 已被占用，可换端口：node serve.js 9443`);
    } else {
      console.error('启动失败: ' + e.message);
    }
    process.exit(1);
  });

  server.listen(port, '0.0.0.0', () => {
    console.log('='.repeat(56));
    console.log('BlueLink 网页已启动（HTTPS，Node 模式）');
    console.log(`  本机访问:  https://localhost:${port}/`);
    for (const ip of localIps()) {
      if (ip !== '127.0.0.1') console.log(`  手机访问:  https://${ip}:${port}/`);
    }
    console.log('');
    console.log('手机和电脑需在同一 Wi-Fi（仅用于首次加载网页；');
    console.log('数据传输走蓝牙，不依赖这个网络）。');
    console.log('首次打开会提示证书不安全 → 选择「继续访问」。');
    console.log('按 Ctrl+C 停止。');
    console.log('='.repeat(56));
  });

  process.on('SIGINT', () => {
    console.log('\n已停止');
    server.close(() => process.exit(0));
  });
}

main();
