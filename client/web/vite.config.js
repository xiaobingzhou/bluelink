import { defineConfig } from 'vite';
import { VitePWA } from 'vite-plugin-pwa';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('.', import.meta.url));
// 证书只在本地开发时存在（已 gitignore）；CI 构建时跳过 HTTPS，避免 readFileSync 抛错。
const keyFile = path.join(root, 'certs/key.pem');
const certFile = path.join(root, 'certs/cert.pem');
const https = fs.existsSync(keyFile) && fs.existsSync(certFile)
  ? { key: fs.readFileSync(keyFile), cert: fs.readFileSync(certFile) }
  : undefined;

// 部署到 GitHub Pages 的子路径时，base 设为 '/bluelink/'；
// 本地开发/独立域名部署时设为 './'（相对路径，两者都兼容）。
const isGitHubPages = process.env.GITHUB_PAGES === '1';

export default defineConfig({
  base: isGitHubPages ? '/bluelink/' : './',
  plugins: [
    VitePWA({
      registerType: 'autoUpdate',
      injectRegister: 'auto',
      manifest: {
        name: 'BlueLink · 蓝牙文本同步',
        short_name: 'BlueLink',
        description: '纯蓝牙多端文本同步',
        lang: 'zh-CN',
        theme_color: '#0f0f13',
        background_color: '#0f0f13',
        display: 'standalone',
        start_url: './',
        icons: [
          { src: './icon-192.png', sizes: '192x192', type: 'image/png' },
          { src: './icon-512.png', sizes: '512x512', type: 'image/png' },
          { src: './icon-maskable-512.png', sizes: '512x512', type: 'image/png', purpose: 'maskable' },
        ],
      },
      workbox: {
        globPatterns: ['**/*.{js,css,html,svg,png,json}'],
        // 单端口模式下本机控制台与 API 不能被 PWA 的导航回退接管
        navigateFallbackDenylist: [/^\/console/, /^\/api\//],
      },
    }),
  ],
  server: { host: true, https, port: 8443, strictPort: true },
  preview: { host: true, https, port: 8443, strictPort: true },
});
