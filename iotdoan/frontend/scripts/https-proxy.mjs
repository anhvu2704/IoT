// HTTPS front door for the dashboard on the LAN: browsers only allow the webcam on HTTPS or localhost.
// Terminates TLS with a self-signed certificate (certs/, created on first run) and forwards to Next.js.
//   node scripts/https-proxy.mjs        HTTPS_PORT (3443) -> TARGET_PORT (3001)
import { execFileSync } from 'node:child_process';
import { X509Certificate } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync } from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HTTPS_PORT = Number(process.env.HTTPS_PORT || 3443);
const TARGET_PORT = Number(process.env.TARGET_PORT || 3001);
const dir = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'certs');
const key = path.join(dir, 'key.pem'), cert = path.join(dir, 'cert.pem');

function localIps() {
  return Object.values(os.networkInterfaces()).flat()
    .filter((a) => a && a.family === 'IPv4').map((a) => a.address);
}

// Certificate must list every current IP, or browsers refuse it: regenerate when the Pi's IP changes (DHCP, new Wi-Fi).
function certCoversIps() {
  try {
    const sans = new X509Certificate(readFileSync(cert)).subjectAltName || '';
    return localIps().every((ip) => sans.includes(`IP Address:${ip}`));
  } catch { return false; }
}

if (!existsSync(key) || !existsSync(cert) || !certCoversIps()) {
  mkdirSync(dir, { recursive: true });
  const san = ['DNS:localhost', `DNS:${os.hostname()}`, `DNS:${os.hostname()}.local`, ...localIps().map((ip) => `IP:${ip}`)].join(',');
  execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-sha256', '-days', '3650',
    '-keyout', key, '-out', cert, '-subj', '/CN=DriverHub', '-addext', `subjectAltName=${san}`], { stdio: 'ignore' });
  console.log(`Đã tạo chứng chỉ tự ký (${san})`);
}

const server = https.createServer({ key: readFileSync(key), cert: readFileSync(cert) }, (req, res) => {
  const upstream = http.request({
    host: '127.0.0.1', port: TARGET_PORT, method: req.method, path: req.url,
    // Keep the browser's Host so Next.js' same-origin check (Origin vs Host) still passes.
    headers: { ...req.headers, 'x-forwarded-proto': 'https', 'x-forwarded-for': req.socket.remoteAddress },
  }, (up) => {
    res.writeHead(up.statusCode || 502, up.headers);
    up.pipe(res); // streams the MJPEG live video as it arrives
  });
  upstream.on('error', (error) => {
    console.error('upstream', req.method, req.url, error.message);
    if (!res.headersSent) res.writeHead(502, { 'content-type': 'text/plain; charset=utf-8' });
    res.end('Dashboard chưa sẵn sàng.');
  });
  // Browser left (e.g. closed the live view): stop the upstream stream too.
  res.on('close', () => { if (!res.writableFinished) upstream.destroy(); });
  req.pipe(upstream);
});
server.listen(HTTPS_PORT, '0.0.0.0', () => {
  for (const ip of localIps().filter((a) => a !== '127.0.0.1')) console.log(`HTTPS dashboard: https://${ip}:${HTTPS_PORT}`);
});
