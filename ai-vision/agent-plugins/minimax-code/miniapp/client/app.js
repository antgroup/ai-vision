const get = id => document.getElementById(id);
let authorization;
let state;
function render(data) {
  state = data;
  const config = data.pending || data.binding;
  get('new').hidden = Boolean(config);
  get('config').hidden = !config;
  if (!config) return;
  for (const [id, key] of [['base', 'base_url'], ['space', 'space_id'], ['endpoint', 'endpoint'], ['mode', 'collection_mode']]) {
    get(id).textContent = config[key];
  }
  get('observer').textContent = data.observer;
  get('activate').hidden = !data.pending;
  get('observe').hidden = !data.binding || Boolean(data.pending) || data.observer === 'observing';
  get('disconnect').hidden = !(config.desktop || data.pending);
  get('details').textContent = data.pending
    ? 'Enabling collection sends session and tool timing, model names, and reported token usage to this destination. Privacy mode omits prompt, reply and tool content.'
    : 'Hooks collect in enabled clients sharing this profile. Keep this Mini App open for live desktop stop events. Removing a shared binding also disconnects those clients.';
}
async function request(path, body) {
  const response = await fetch(path, body === undefined ? {} : { method: 'POST', headers: {
    'content-type': 'application/json', 'x-aivision-miniapp': '1',
  }, body: JSON.stringify(body) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Request failed.');
  render(data);
}
function preview(source) {
  authorization = undefined;
  try {
    const candidate = JSON.parse(source);
    const url = new URL(candidate.base_url);
    if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password &&
        candidate.installation_token && candidate.agent_uuid && candidate.space_id) authorization = candidate;
  } catch { /* Incomplete paste. */ }
  get('destination').textContent = authorization
    ? 'Exchange this one-time authorization with ' + authorization.base_url + ' for space ' + authorization.space_id + '.'
    : '';
  get('exchange').disabled = !authorization;
}
get('grant').oninput = () => preview(get('grant').value);
get('grant-file').onchange = async () => {
  const input = get('grant-file');
  const file = input.files[0];
  input.value = '';
  if (!file) return;
  if (file.size > 8192) { get('notice').textContent = 'Authorization file is too large.'; return; }
  try {
    get('grant').value = '';
    preview(await file.text());
  } catch { get('notice').textContent = 'Cannot read authorization file.'; }
};
for (const id of ['exchange', 'activate', 'disconnect', 'observe']) {
  get(id).onclick = async () => {
    const button = get(id);
    button.disabled = true;
    get('notice').textContent = '';
    try {
      await request('/' + id, id === 'exchange' ? authorization : {});
      if (id === 'exchange') {
        get('grant').value = '';
        get('grant').oninput();
      }
    } catch (error) { get('notice').textContent = error.message; }
    finally { button.disabled = id === 'exchange' && !authorization; }
  };
}
async function load() {
  await request('/status');
  // An existing desktop-issued binding records the user's explicit opt-in.
  if (state.binding?.desktop && !state.pending && state.observer === 'off') await request('/observe', {});
}
load().catch(error => { get('notice').textContent = error.message; });
window.addEventListener('focus', () => request('/status').catch(error => { get('notice').textContent = error.message; }));
