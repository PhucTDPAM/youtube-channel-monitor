/* Bản online: hỏi mật khẩu, giải mã dữ liệu ngay trên trình duyệt rồi mới chạy app.js. */
(() => {
  const STORE = 'monitor-key';
  let key = null;
  let core = null;
  const shards = new Map();

  const toBytes = (b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  const toB64 = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes)));
  const importKey = (raw) => crypto.subtle.importKey('raw', raw, 'AES-GCM', false, ['decrypt']);

  async function readSealed(url) {
    const res = await fetch(url, { cache: 'no-cache' });
    if (!res.ok) throw Object.assign(new Error(`Không tải được dữ liệu (lỗi ${res.status})`), { status: res.status });
    const raw = new Uint8Array(await res.arrayBuffer());
    const plain = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: raw.slice(0, 12) }, key, raw.slice(12));
    const stream = new Blob([plain]).stream().pipeThrough(new DecompressionStream('gzip'));
    return JSON.parse(await new Response(stream).text());
  }

  async function loadCore() {
    const next = await readSealed(`core.enc?t=${Date.now()}`);
    if (core && core.build !== next.build) shards.clear();
    core = next;
  }

  async function shardName(route) {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(route));
    return [...new Uint8Array(digest).slice(0, 1)].map((b) => b.toString(16).padStart(2, '0')).join('');
  }

  window.staticApi = async (path, options) => {
    if (options && options.method && options.method !== 'GET') {
      throw new Error('Bản online chỉ để xem, không sửa được dữ liệu.');
    }
    if (path === '/api/status') await loadCore();
    if (path in core.routes) return core.routes[path];
    const name = await shardName(path);
    if (!shards.has(name)) {
      // Lỗi tạm thời không được nhớ lại: lần xem sau sẽ tải lại mảnh này.
      try {
        shards.set(name, await readSealed(`s/${name}.enc?v=${core.build}`));
      } catch (err) {
        if (err.status !== 404) throw new Error('Không tải được dữ liệu. Hãy thử lại sau ít phút.');
        shards.set(name, {});
      }
    }
    if (path in shards.get(name)) return shards.get(name)[path];
    throw new Error(path.startsWith('/api/published')
      ? 'Bản online chỉ lưu sẵn 30 ngày gần nhất.'
      : 'Không tìm thấy dữ liệu.');
  };

  function startApp() {
    const lock = document.createElement('button');
    lock.type = 'button';
    lock.className = 'ghost';
    lock.textContent = 'Khoá';
    lock.addEventListener('click', () => {
      try { localStorage.removeItem(STORE); sessionStorage.removeItem(STORE); } catch (err) { /* Bỏ qua. */ }
      location.reload();
    });
    document.querySelector('.actions').prepend(lock);
    const script = document.createElement('script');
    script.src = 'app.js';
    document.body.append(script);
  }

  function savedKey() {
    try { return localStorage.getItem(STORE) || sessionStorage.getItem(STORE); } catch (err) { return null; }
  }

  function saveKey(raw, remember) {
    try { (remember ? localStorage : sessionStorage).setItem(STORE, toB64(raw)); } catch (err) { /* Lần sau nhập lại. */ }
  }

  function showLogin(message) {
    const screen = document.createElement('div');
    screen.className = 'login-screen';
    const form = document.createElement('form');
    form.className = 'login-box';
    const title = document.createElement('h1');
    title.textContent = 'YouTube Channel Monitor';
    const hint = document.createElement('p');
    hint.className = 'muted';
    hint.textContent = 'Dữ liệu đã mã hoá. Nhập mật khẩu để xem.';
    const input = document.createElement('input');
    input.type = 'password';
    input.required = true;
    input.autocomplete = 'current-password';
    input.placeholder = 'Mật khẩu';
    input.setAttribute('aria-label', 'Mật khẩu');
    const rememberLabel = document.createElement('label');
    rememberLabel.className = 'setting';
    const remember = document.createElement('input');
    remember.type = 'checkbox';
    remember.checked = true;
    rememberLabel.append(remember, 'Ghi nhớ trên máy này');
    const button = document.createElement('button');
    button.className = 'primary';
    button.textContent = 'Mở khoá';
    const error = document.createElement('p');
    error.className = 'error';
    error.setAttribute('role', 'alert');
    error.textContent = message || '';
    form.append(title, hint, input, rememberLabel, button, error);
    screen.append(form);
    document.body.append(screen);
    input.focus();

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      button.disabled = true;
      error.textContent = '';
      button.textContent = 'Đang mở…';
      try {
        const meta = await (await fetch(`meta.json?t=${Date.now()}`, { cache: 'no-cache' })).json();
        const base = await crypto.subtle.importKey('raw', new TextEncoder().encode(input.value), 'PBKDF2', false, ['deriveBits']);
        const raw = await crypto.subtle.deriveBits(
          { name: 'PBKDF2', hash: 'SHA-256', salt: toBytes(meta.salt), iterations: meta.iterations }, base, 256);
        key = await importKey(raw);
        await loadCore();
        saveKey(raw, remember.checked);
        screen.remove();
        startApp();
      } catch (err) {
        error.textContent = err.name === 'OperationError' ? 'Sai mật khẩu.' : `Chưa mở được: ${err.message}`;
        button.disabled = false;
        button.textContent = 'Mở khoá';
      }
    });
  }

  async function boot() {
    const saved = savedKey();
    if (saved) {
      try {
        key = await importKey(toBytes(saved));
        await loadCore();
        startApp();
        return;
      } catch (err) {
        try { localStorage.removeItem(STORE); sessionStorage.removeItem(STORE); } catch (e) { /* Bỏ qua. */ }
      }
    }
    showLogin();
  }
  boot();
})();
