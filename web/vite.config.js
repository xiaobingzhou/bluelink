import { defineConfig } from 'vite';
import { VitePWA } from 'vite-plugin-pwa';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('.', import.meta.url));
const https = {
  key: fs.readFileSync(path.join(root, 'certs/key.pem')),
  cert: fs.readFileSync(path.join(root, 'certs/cert.pem')),
};

// 部署到 GitHub Pages 的子路径时，base 设为 '/bluelink/'；
// 本地开发/独立域名部署时设为 './'（相对路径，两者都兼容）。
const isGitHubPages = process.env.GITHUB_PAGES === '1';

export default defineConfig({
  base: isGitHubPages ? '/bluelink/' : './',
  plugins: [
    VitePWA({
      registerType: 'prompt',
      injectRegister: 'auto',
      manifest: {
        name: 'BlueLink · 蓝牙文本同步',
        short_name: 'BlueLink',
        description: '纯蓝牙多端文本同步',
        theme_color: '#0f0f13',
        background_color: '#0f0f13',
        display: 'standalone',
        start_url: './',
        icons: [],
      },
      workbox: { globPatterns: ['**/*.{js,css,html,svg,png,json}'] },
    }),
  ],
  server: { host: true, https, port: 8443, strictPort: true },
  preview: { host: true, https, port: 8443, strictPort: true },
});
