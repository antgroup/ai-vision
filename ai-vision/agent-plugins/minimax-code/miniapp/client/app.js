const get = id => document.getElementById(id);
const chinese = /^zh\b/i.test(navigator.language);
document.documentElement.lang = chinese ? 'zh-Hans' : 'en';
const english = {
  grantPlaceholder: 'Paste the copied JSON',
  unavailable: 'Could not check this profile.',
  invalidGrant: 'Copy the Desktop authorization again from Agent Market, or import its JSON file.',
  fileTooLarge: 'The authorization file is too large. Use the JSON from Agent Market.',
  fileFailed: 'Could not read this file. Try importing it again or paste the authorization instead.',
  exchangeWith: 'The authorization will be sent to',
  reviewTitle: 'Confirm where traces go',
  reviewGuide: 'Check that this is the space and endpoint you expect before enabling collection.',
  connectedTitle: 'AI Vision is connected',
  connectedGuide: 'This destination is shared by enabled MiniMax clients using this profile.',
  privacy: 'Privacy',
  full: 'Full',
  privateNote: 'Privacy mode sends tool and model activity, timings, and reported token usage. Prompts, replies, and tool content are hidden.',
  fullNote: 'Full mode sends prompts, replies, and tool content along with activity, timings, and reported token usage.',
  observing: 'Observer active',
  stopped: 'Observer off',
  permission: 'Check session.read',
  paused: 'Observer stopped',
  activeHelp: 'Keep this Mini App running to receive live desktop Stop events.',
  offHelp: 'Start the desktop observer to receive live Stop events.',
  retryHelp: 'Check that this Mini App has session.read permission, then restart the observer.',
  restart: 'Restart desktop observer',
  start: 'Start desktop observer',
  discarded: 'Authorization discarded. Generate a new Desktop authorization in Agent Market.',
  requestFailed: 'Could not complete this action. Try again.',
};
const simplified = {
  title: '接入 AI Vision', intro: '在你的 AI Vision 空间查看 MiniMax Code 的模型调用、工具执行和 Token 用量。',
  authorize: '获取授权', review: '核对目的地', connect: '完成接入',
  loading: '正在检查当前配置…', retry: '重试',
  grantTitle: '粘贴安装授权',
  sourceTitle: '授权 JSON 从哪里获取？', marketPath: 'AI Vision 的 Agent 市场 › MiniMax Code (Beta) › 桌面客户端',
  grantGuide: '在该页点击「生成安装授权」，再点「复制安装授权」，回到这里粘贴。',
  grantLabel: '授权 JSON', grantPlaceholder: '粘贴复制的授权 JSON', importFile: '导入 JSON 文件',
  unavailable: '无法检查当前配置。',
  invalidGrant: '请从 Agent 市场重新复制桌面授权，或导入对应的 JSON 文件。',
  fileTooLarge: '授权文件过大，请使用 Agent 市场提供的 JSON。',
  fileFailed: '无法读取该文件。请重新导入，或直接粘贴授权信息。',
  exchangeWith: '授权信息将发送到',
  reviewTitle: '确认 Trace 上报位置', reviewGuide: '开启采集前，请核对空间和上报端点。',
  vision: 'AI Vision', space: '空间 ID', endpoint: '上报端点', mode: '采集模式',
  activate: '开启采集', cancel: '丢弃授权',
  connectedTitle: '已连接 AI Vision', connectedGuide: '使用同一配置目录且已启用插件的 MiniMax 客户端共用此上报位置。',
  privacy: '隐私模式', full: '完整模式',
  privateNote: '隐私模式采集工具和模型活动、耗时和已上报的 Token 用量，隐藏提示词、回复和工具内容。',
  fullNote: '完整模式采集活动、耗时和已上报的 Token 用量，也会上报提示词、回复和工具内容。',
  observing: '正在观测', stopped: '观测未开启', permission: '需检查权限', paused: '观测已停止',
  activeHelp: '保持 Mini App 运行即可收到桌面端实时停止事件。',
  offHelp: '开启桌面观测后，即可收到实时停止事件。',
  retryHelp: '请检查 Mini App 的 session.read 权限，然后重启桌面观测。',
  nextTitle: '查看第一条 Trace', nextGuide: '请 MiniMax Code 读取一个项目文件，再到 AI Vision 的 MiniMax Code (Beta) → Agent 轨迹，查看这次工具调用和模型的 Token 用量。',
  start: '开启桌面观测', restart: '重启桌面观测', manage: '管理共享连接', disconnect: '移除连接',
  removeGuide: '移除此连接会停止同一 MiniMax 配置中的客户端采集。',
  discarded: '已丢弃授权。请在 Agent 市场生成新的桌面授权。',
  requestFailed: '操作未完成，请重试。',
};
const copy = chinese ? simplified : english;
for (const element of document.querySelectorAll('[data-copy]')) {
  element.textContent = copy[element.dataset.copy] ?? element.textContent;
}
get('grant').placeholder = copy.grantPlaceholder;
if (chinese) document.title = simplified.title;

let authorization;
let busy = false;
let revision = 0;
let entryRevision = 0;
let phase = 'startup';

function notice(message, error = true) {
  get('notice').textContent = message;
  get('notice').dataset.error = String(error);
  get('notice').hidden = !message;
}

function setControls() {
  get('exchange').disabled = busy || !authorization;
  for (const id of ['grant', 'grant-file', 'activate', 'cancel', 'disconnect', 'observe', 'retry']) {
    get(id).disabled = busy;
  }
}

function clearEntry() {
  authorization = undefined;
  get('grant').value = '';
  get('file-name').textContent = '';
  get('grant-preview').hidden = true;
}

function render(data, focus = false) {
  const config = data.pending || data.binding;
  const next = data.pending ? 'review' : data.binding ? 'connect' : 'authorize';
  const changed = next !== phase;
  phase = next;
  get('startup').hidden = true;
  get('steps').hidden = false;
  get('new').hidden = Boolean(config);
  get('config').hidden = !config;
  for (const step of get('steps').children) {
    if (step.id === 'step-' + phase) step.setAttribute('aria-current', 'step');
    else step.removeAttribute('aria-current');
  }
  if (config) {
    const pending = Boolean(data.pending);
    const full = config.collection_mode === 'full';
    get('config-title').textContent = pending ? copy.reviewTitle : copy.connectedTitle;
    get('config-guide').textContent = pending ? copy.reviewGuide : copy.connectedGuide;
    for (const [id, key] of [['base', 'base_url'], ['space', 'space_id'], ['endpoint', 'endpoint']]) {
      get(id).textContent = config[key];
    }
    get('mode').textContent = full ? copy.full : copy.privacy;
    get('privacy-note').textContent = full ? copy.fullNote : copy.privateNote;
    const active = data.observer === 'observing';
    const off = data.observer === 'off';
    const observer = get('observer');
    observer.hidden = pending;
    observer.dataset.active = String(active);
    observer.textContent = active ? copy.observing : off ? copy.stopped :
      data.observer.startsWith('unavailable') ? copy.permission : copy.paused;
    get('observer-help').textContent = active ? copy.activeHelp : off ? copy.offHelp : copy.retryHelp;
    get('review-actions').hidden = !pending;
    get('next').hidden = pending;
    get('observe').hidden = active || pending;
    get('observe').textContent = off ? copy.start : copy.restart;
    get('manage').hidden = pending || !config.desktop;
    if (changed) get('manage').open = false;
  }
  if (changed && focus) get(config ? 'config-title' : 'grant-title').focus();
  setControls();
}

async function request(path, body) {
  const response = await fetch(path, body === undefined ? {} : { method: 'POST', headers: {
    'content-type': 'application/json', 'x-aivision-miniapp': '1',
  }, body: JSON.stringify(body) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || copy.requestFailed);
  return data;
}

function preview(source) {
  authorization = undefined;
  const grantPreview = get('grant-preview');
  grantPreview.hidden = true;
  notice('');
  try {
    if (!source.trim()) return;
    const candidate = JSON.parse(source);
    const url = new URL(candidate.base_url);
    const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
    const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
    if (!(url.protocol === 'https:' || (url.protocol === 'http:' && loopback)) ||
        url.username || url.password || url.search || url.hash ||
        !uuid.test(candidate.space_id) || !uuid.test(candidate.agent_uuid) ||
        typeof candidate.installation_token !== 'string' ||
        !/^aiv-install-[A-Za-z0-9_-]{1,512}$/.test(candidate.installation_token)) {
      throw new Error(copy.invalidGrant);
    }
    authorization = {
      base_url: url.href, agent_uuid: candidate.agent_uuid, space_id: candidate.space_id,
      installation_token: candidate.installation_token,
    };
    grantPreview.textContent = copy.exchangeWith + ' ' + url.origin;
    grantPreview.hidden = false;
  } catch {
    notice(copy.invalidGrant);
  } finally {
    setControls();
  }
}

get('grant').oninput = () => {
  entryRevision += 1;
  get('file-name').textContent = '';
  preview(get('grant').value);
};
get('grant-file').onchange = async () => {
  const input = get('grant-file');
  const file = input.files[0];
  input.value = '';
  if (!file) return;
  const current = ++entryRevision;
  clearEntry();
  setControls();
  if (file.size > 8192) { notice(copy.fileTooLarge); return; }
  try {
    const source = await file.text();
    if (current !== entryRevision) return;
    preview(source);
    if (authorization) get('file-name').textContent = file.name;
  } catch { if (current === entryRevision) notice(copy.fileFailed); }
};

async function act(action) {
  if (busy || (action === 'exchange' && !authorization)) return;
  busy = true;
  revision += 1;
  setControls();
  notice('');
  try {
    const data = await request('/' + action, action === 'exchange' ? authorization : {});
    if (action === 'exchange') clearEntry();
    render(data, true);
    if (action === 'discard') notice(copy.discarded, false);
  } catch (error) {
    notice(error.message);
    // Confirmation can persist the binding before the host rejects observation.
    if (action === 'activate') await refresh(false);
  } finally {
    busy = false;
    setControls();
  }
}

get('grant-form').onsubmit = event => {
  event.preventDefault();
  void act('exchange');
};
get('activate').onclick = () => act('activate');
get('observe').onclick = () => act('observe');
get('cancel').onclick = () => act('discard');
get('disconnect').onclick = () => act('disconnect');

async function refresh(resume) {
  const current = revision;
  try {
    const data = await request('/status');
    if (current !== revision) return;
    render(data);
    // A desktop-issued binding records the user's explicit consent.
    if (resume && data.binding?.desktop && !data.pending && data.observer === 'off') await act('observe');
  } catch (error) {
    if (current !== revision) return;
    if (phase === 'startup') {
      get('startup-title').textContent = copy.unavailable;
      get('retry').hidden = false;
    }
    notice(error.message);
  }
}

get('retry').onclick = () => refresh(true);
void refresh(true);
window.addEventListener('focus', () => { if (!busy) void refresh(false); });
