'use strict';

const os = require('node:os');
const fsSync = require('node:fs');
const { execFileSync } = require('node:child_process');

function mapArch(value) {
  const arch = String(value || '').toLowerCase();
  if (arch === 'x64' || arch === 'amd64' || arch === 'x86_64') return 'x86_64';
  if (arch === 'arm64' || arch === 'aarch64') return 'arm64';
  if (arch === 'ia32' || arch === 'x86') return 'x86';
  if (arch === 'loong64' || arch === 'loongarch64') return 'loongarch64';
  return arch;
}

function parseOsRelease(text) {
  const result = {};
  for (const line of String(text || '').split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith('#') || !trimmed.includes('=')) continue;
    const index = trimmed.indexOf('=');
    const key = trimmed.slice(0, index).trim();
    let value = trimmed.slice(index + 1).trim();
    if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
      value = value.slice(1, -1);
    }
    result[key] = value;
  }
  return result;
}

function safeExec(execImpl, command, args, options = {}) {
  try {
    return String(execImpl(command, args, { encoding: 'utf8', timeout: options.timeoutMs || 3000, stdio: ['ignore', 'pipe', 'ignore'] }) || '').trim();
  } catch {
    return '';
  }
}

function compareVersionTuples(left, right) {
  const a = String(left || '').split('.').map(part => Number(part) || 0);
  const b = String(right || '').split('.').map(part => Number(part) || 0);
  const maxLen = Math.max(a.length, b.length);
  for (let index = 0; index < maxLen; index += 1) {
    const diff = (a[index] || 0) - (b[index] || 0);
    if (diff !== 0) return diff;
  }
  return 0;
}

function highestGlibcxxVersion(rawText) {
  const matches = String(rawText || '').matchAll(/GLIBCXX_([0-9]+\.[0-9]+(?:\.[0-9]+)?)/g);
  let best = '';
  for (const match of matches) {
    const candidate = match[1];
    if (!best || compareVersionTuples(candidate, best) > 0) {
      best = candidate;
    }
  }
  return best;
}

/**
 * 只采集检查契约需要的最小平台字段，不返回完整设备报告。
 * 必需字段缺失时返回 null，由调用方进入 PLATFORM_UNVERIFIED 恢复，禁止静默猜测。
 */
function detectPlatform(options = {}) {
  const platform = options.platform || process.platform;
  const env = options.env || process.env;
  const processArch = options.processArch || process.arch;
  // On Windows under WOW64/ARM64 emulation, os.arch()/process.arch reflects the
  // process architecture while PROCESSOR_ARCHITEW6432 reflects the native machine.
  const nativeArchRaw = options.nativeArch
    || (platform === 'win32' && env && env.PROCESSOR_ARCHITEW6432 ? env.PROCESSOR_ARCHITEW6432 : '')
    || options.arch
    || os.arch();
  const osRelease = options.osRelease || os.release();
  const fs = options.fs || fsSync;
  const exec = options.execFileSync || execFileSync;

  if (platform === 'win32') {
    const parts = String(osRelease || '').split('.');
    const osBuild = Number(parts[2]);
    if (!Number.isInteger(osBuild) || osBuild <= 0) return null;
    return {
      os: 'windows',
      device_type: 'desktop',
      native_arch: mapArch(nativeArchRaw),
      process_arch: mapArch(processArch),
      os_build: osBuild,
    };
  }

  if (platform === 'linux') {
    let releaseText = '';
    try {
      releaseText = fs.readFileSync('/etc/os-release', 'utf8');
    } catch {
      return null;
    }
    const distro = parseOsRelease(releaseText);
    const id = String(distro.ID || '').toLowerCase();
    const name = `${distro.NAME || ''} ${distro.PRETTY_NAME || ''}`.toLowerCase();
    if (!id.includes('kylin') && !name.includes('kylin')) return null;
    const versionText = String(distro.VERSION || distro.PRETTY_NAME || '');
    const versionId = String(distro.VERSION_ID || '').toLowerCase();
    const release = versionId.startsWith('v') ? versionId : `v${versionId}`;
    const spMatch = /SP\s*([0-9]+)/i.exec(String(distro.KYLIN_SP || versionText));
    const releaseIdMatch = /([0-9]{4})/.exec(String(distro.KYLIN_RELEASE_ID || distro.BUILD_ID || versionText));
    const dpkgArch = safeExec(exec, 'dpkg', ['--print-architecture']);
    const abi = dpkgArch === 'loongarch64' ? 'abi1' : dpkgArch === 'loong64' ? 'abi2' : 'unknown';
    const elfCandidates = ['/lib64/ld.so.1', '/lib64/ld-linux-loongarch-lp64d.so.1'];
    let elfInterpreter = '';
    for (const candidate of elfCandidates) {
      try {
        if (fs.existsSync(candidate)) {
          elfInterpreter = candidate;
          break;
        }
      } catch {
        // ignore
      }
    }
    const glibcRaw = safeExec(exec, 'getconf', ['GNU_LIBC_VERSION']);
    const glibc = (/glibc\s+([0-9.]+)/i.exec(glibcRaw) || [])[1] || '';
    const libstdcxxCandidates = [
      '/lib/loongarch64-linux-gnu/libstdc++.so.6',
      '/usr/lib/loongarch64-linux-gnu/libstdc++.so.6',
      '/usr/lib64/libstdc++.so.6',
    ];
    let glibcxx = '';
    for (const libPath of libstdcxxCandidates) {
      const glibcxxRaw = safeExec(exec, 'strings', [libPath]);
      const highest = highestGlibcxxVersion(glibcxxRaw);
      if (highest && (!glibcxx || compareVersionTuples(highest, glibcxx) > 0)) {
        glibcxx = highest;
      }
      if (glibcxx) break;
    }
    let cpuInfo = '';
    try {
      cpuInfo = fs.readFileSync('/proc/cpuinfo', 'utf8');
    } catch {
      cpuInfo = '';
    }
    const hasLsx = /\blsx\b/i.test(cpuInfo);
    if (!release || !spMatch || !releaseIdMatch || !dpkgArch || !elfInterpreter || !glibc || !glibcxx) {
      return null;
    }
    return {
      os: 'linux',
      device_type: 'desktop',
      native_arch: mapArch(nativeArchRaw),
      process_arch: mapArch(processArch),
      distribution: 'kylin-desktop',
      release,
      sp: `sp${spMatch[1]}`,
      release_id: releaseIdMatch[1],
      abi,
      dpkg_arch: dpkgArch,
      elf_interpreter: elfInterpreter,
      glibc,
      glibcxx,
      cpu_features: hasLsx ? ['lsx'] : [],
    };
  }

  return null;
}

module.exports = {
  detectPlatform,
  mapArch,
  parseOsRelease,
};
