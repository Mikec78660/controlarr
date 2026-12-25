const $ = (s, el=document) => el.querySelector(s);
async function api(url, opts={}) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}
function mb(bytes) { if (!bytes) return '0 B'; const u=['B','KB','MB','GB','TB']; let i=0; let v=bytes; while (v>=1024 && i<u.length-1) { v/=1024; i++; } return v.toFixed(i?1:0)+' '+u[i]; }
function esc(s) { return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
let state = { services:{}, mounts:{}, instances:[], backups:[], backupFiles:[], settings:{}, nodes:[], library:{}, events:[], keys:[] };

function fillNodeSelect(selected) {
  const sel = $('#deploy-form').pve_node;
  if (!sel) return;
  const nodes = state.nodes || [];
  sel.innerHTML = '';
  if (!nodes.length) {
    const o = document.createElement('option');
    o.value = selected || '';
    o.textContent = o.value ? o.value + ' (no Proxmox API configured)' : 'no Proxmox hosts found';
    sel.appendChild(o);
    return;
  }
  for (const n of nodes) {
    const o = document.createElement('option');
    o.value = n.node;
    o.textContent = n.node + (n.local ? ' (this host)' : '') + (n.online === false ? ' (offline)' : '');
    if (n.online === false) o.disabled = true;
    sel.appendChild(o);
  }
  const pick = selected || state.settings.pve_node || (nodes.find(n => n.online !== false) || nodes[0]).node;
  if (pick && [...sel.options].some(o => o.value === pick && !o.disabled)) sel.value = pick;
  else {
    const firstOnline = [...sel.options].find(o => !o.disabled);
    if (firstOnline) sel.value = firstOnline.value;
  }
}

async function refresh() {
  const health = await api('/api/health');
  const hp = $('#health-pill');
  hp.textContent = health.ok ? 'online' : 'offline';
  hp.className = 'pill ' + (health.ok ? 'ok' : 'err');

  const [cat, inst, bk, st, pn, lib, ev, keys] = await Promise.all([
    api('/api/catalog'), api('/api/instances'), api('/api/backups'), api('/api/settings'),
    api('/api/pve/nodes').catch(() => ({ nodes: [] })),
    api('/api/library').catch(() => ({})),
    api('/api/events?limit=200').catch(() => ({ events: [] })),
    api('/api/keys').catch(() => ({ keys: [] }))
  ]);
  state = { services: cat.services, mounts: cat.mounts, instances: inst.instances, backups: bk.backups, backupFiles: bk.files || [], settings: st, nodes: pn.nodes || [], library: lib || {}, events: ev.events || [], keys: keys.keys || [] };

  const running = state.instances.filter(i => i.status === 'running').length;
  const backupCount = state.backups.length;
  $('#stats').innerHTML = `
    <div class="card"><div class="label">Services</div><div class="value">${Object.keys(state.services).length}</div></div>
    <div class="card"><div class="label">Instances</div><div class="value">${state.instances.length}</div></div>
    <div class="card"><div class="label">Running</div><div class="value">${running}</div></div>
    <div class="card"><div class="label">Backup sets</div><div class="value">${backupCount}</div></div>
    <div class="card"><div class="label">Backup store</div><div class="value" style="font-size:13px;color:#8fa3ba">${health.backup_root}</div></div>`;

  $('#library-stats').innerHTML = `
    <div class="card"><div class="label">Movies</div><div class="value">${state.library.movies ?? 0}</div></div>
    <div class="card"><div class="label">TV shows</div><div class="value">${state.library.shows ?? 0}</div></div>
    <div class="card"><div class="label">Episodes</div><div class="value">${state.library.episodes ?? 0}</div></div>
    <div class="card"><div class="label">Music artists</div><div class="value">${state.library.artists ?? 0}</div></div>
    <div class="card"><div class="label">Albums</div><div class="value">${state.library.albums ?? 0}</div></div>
    <div class="card"><div class="label">Songs</div><div class="value">${state.library.songs ?? 0}</div></div>`;

  $('#service-grid').innerHTML = Object.entries(state.services).map(([id, s]) => `
    <div class="svc">
      <h3>${s.name}</h3>
      <p>${s.description}</p>
      <div class="meta">
        ${s.web_port ? `<span class="tag">port ${s.web_port}</span>` : ''}
        <span class="tag">${s.cores} vCPU · ${s.memory_mb} MB</span>
        ${s.needs_gpu ? '<span class="tag warn">GPU</span>' : ''}
      </div>
      <div class="svc-actions"><button class="primary" onclick="openDeploy('${id}')">Deploy</button></div>
    </div>`).join('');

  $('#instance-grid').innerHTML = state.instances.length ? state.instances.map(i => {
    const live = i.status;
    const up = live === 'running';
    const busy = live === 'deploying';
    const dotCls = up ? 'green' : (busy ? 'warn' : 'red');
    const label = (i.exists === false && live === 'planned') ? 'not created' : live;
    const svc = state.services[i.app] || {};
    const canDeploy = busy || !i.vmid || ['planned', 'error', 'missing'].includes(live);
    const startDisabled = up || busy || i.exists === false;
    const stopDisabled = !up;
    const rebootDisabled = !up;
    const backupDisabled = !up;
    const webUrl = i.web_url || (svc.web_port ? `http://${i.hostname}:${svc.web_port}` : null);
    const setupToken = (i.config && i.config.setup_token) || '';
    return `<div class="svc" data-slug="${i.slug}">
      <h3><span class="status-dot ${dotCls}"></span>${i.slug}</h3>
      <p>${svc.name || i.app} · ${i.hostname}${i.vmid ? ' · CT ' + i.vmid : ''}</p>
      <div class="meta">
        <span class="tag ${up ? 'green' : (busy ? 'warn' : 'red')}">${label}</span>
        <span class="tag">${i.cores} vCPU · ${i.memory_mb} MB · ${i.disk_gb} GB</span>
        ${i.pve_node ? `<span class="tag">${i.pve_node}</span>` : ''}
        ${i.autogrow_enabled ? '<span class="tag">autogrow</span>' : ''}
      </div>
      ${setupToken ? `<div class="key-cell" style="margin:8px 0"><span class="sub">First-run setup token</span> <code>${esc(setupToken)}</code><button onclick="copyText(this.dataset.value)" data-value="${esc(setupToken)}">Copy</button></div>` : ''}
      <div class="svc-actions">
        ${webUrl ? `<a class="btn primary" href="${webUrl}" target="_blank" rel="noopener">Open WebUI</a>` : ''}
        <button onclick="openEdit('${i.slug}')">Settings</button>
        ${canDeploy ? `<button class="primary" onclick="deployInst('${i.slug}')" ${busy ? 'disabled' : ''}>${busy ? 'Deploying…' : (i.vmid ? 'Re-deploy LXC' : 'Deploy LXC')}</button>` : ''}
        <button onclick="backup('${i.slug}')" ${backupDisabled ? 'disabled' : ''}>Backup</button>
        <button onclick="power('${i.slug}','start')" ${startDisabled ? 'disabled' : ''}>Start</button>
        <button onclick="power('${i.slug}','stop')" ${stopDisabled ? 'disabled' : ''}>Stop</button>
        <button onclick="power('${i.slug}','reboot')" ${rebootDisabled ? 'disabled' : ''}>Reboot</button>
        <button class="danger" onclick="removeInst('${i.slug}')">Remove</button>
      </div>
    </div>`;
  }).join('') : '<div class="empty">No instances yet — deploy a service above.</div>';

  const keyRows = state.keys || [];
  $('#api-key-list').innerHTML = keyRows.length ? keyRows.map(k => {
    const key = k.api_key || '';
    const keyHtml = key
      ? `<code>${esc(key)}</code><button onclick="copyText(this.dataset.value)" data-value="${esc(key)}">Copy</button>`
      : '<span class="sub">not discovered yet — click Sync services now</span>';
    return `<div class="list-row key-row">
      <span><strong>${esc(k.name)}</strong> · ${esc(k.slug)} <span class="sub">(${esc(k.kind)})</span><br><span class="sub">${esc(k.url || '')}</span></span>
      <span class="key-cell">${keyHtml}</span>
    </div>`;
  }).join('') : '<div class="empty">No Arr/Prowlarr instances yet.</div>';

  const evs = state.events || [];
  $('#log-list').innerHTML = evs.length ? evs.map(e => {
    const ts = new Date(e.ts * 1000).toLocaleString();
    return `<div class="list-row log-row"><span><span class="log-level ${e.level}">${e.level.toUpperCase()}</span> ${e.message}</span><span class="sub">${ts}</span></div>`;
  }).join('') : '<div class="empty">No log entries yet.</div>';

  const bf = state.backupFiles || [];
  $('#backup-list').innerHTML = bf.length ? bf.map(b => `
    <div class="list-row"><span><strong>${b.slug}</strong> · ${b.name}<br><span class="sub">${b.path}</span></span>
    <span class="sub">${mb(b.bytes)} · ${new Date(b.modified * 1000).toLocaleString()}</span></div>`).join('')
    : '<div class="empty">No backups in the backup store yet.</div>';

  const f = $('#settings-form');
  for (const k of ['pve_url','pve_node','domain','host_media_root','host_scratch_root','host_backup_root','webui_default_username']) if (document.activeElement?.name !== k) f[k].value = state.settings[k] || '';
  if (document.activeElement?.name !== 'pve_token_id') f.pve_token_id.placeholder = state.settings.pve_token_id_set ? 'configured (leave blank to keep)' : 'root@pam!controlarr';
  if (document.activeElement?.name !== 'pve_token_secret') f.pve_token_secret.placeholder = state.settings.pve_token_secret_set ? 'configured (leave blank to keep)' : 'token secret';
  if (document.activeElement?.name !== 'pve_root_password') f.pve_root_password.placeholder = state.settings.pve_root_password_set ? 'configured (leave blank to keep)' : 'not set — needed for bind mounts/GPU';
  if (document.activeElement?.name !== 'webui_default_password') f.webui_default_password.placeholder = state.settings.webui_default_password_set ? 'configured (leave blank to keep)' : 'not set — used for new qBittorrent instances';
}

window.openDeploy = function(appId) {
  const s = state.services[appId];
  const f = $('#deploy-form');
  f.reset();
  f.app.value = appId;
  f.slug.value = s.default_slug || appId;
  f.slug.value += '-dev';
  f.hostname.value = f.slug.value + '.lan';
  f.cores.value = s.cores; f.memory_mb.value = s.memory_mb; f.disk_gb.value = s.disk_gb;
  fillNodeSelect(state.settings.pve_node || (state.nodes.find(n => n.online !== false) || {}).node || '');
  f.autogrow_threshold.value = 90; f.autogrow_increment_gb.value = 0.5;
  const webuiRow = $('#deploy-webui-fields');
  if (s.webui_auth) {
    webuiRow.classList.remove('hidden');
    f.webui_username.value = state.settings.webui_default_username || 'admin';
    f.webui_password.value = '';
    f.webui_password.placeholder = state.settings.webui_default_password_set ? 'leave blank to use default from Settings' : 'set a password (required)';
  } else {
    webuiRow.classList.add('hidden');
    f.webui_username.value = '';
    f.webui_password.value = '';
  }
  $('#deploy-title').textContent = 'Deploy ' + s.name;
  $('#restore-row').classList.add('hidden');
  f.restore_from_backup.checked = false;
  const isQbt = s.webui_auth === 'qbittorrent';
  $('#deploy-default-download-row').classList.toggle('hidden', !isQbt);
  if (isQbt) f.default_download_client.checked = true;
  $('#deploy-note').textContent = '';
  $('#deploy-rootpw-note').classList.toggle('hidden', !!state.settings.pve_root_password_set);
  $('#deploy-modal').classList.remove('hidden');
  checkBackup();
};
function checkBackup() {
  const f = $('#deploy-form');
  const slug = f.slug.value.trim();
  if (!slug) return;
  api('/api/backups/' + encodeURIComponent(slug)).then(b => {
    const row = $('#restore-row');
    if (b && b.exists && b.files > 0) { row.classList.remove('hidden'); $('#deploy-note').textContent = 'Existing backup found: ' + mb(b.bytes) + ' (' + b.files + ' files).'; }
    else { row.classList.add('hidden'); f.restore_from_backup.checked = false; $('#deploy-note').textContent = ''; }
  }).catch(() => {});
}
$('#deploy-close').onclick = () => $('#deploy-modal').classList.add('hidden');
$('#deploy-form').slug.addEventListener('input', e => {
  if (!e.target.dataset.edited) $('#deploy-form').hostname.value = e.target.value + '.lan';
  checkBackup();
});
$('#deploy-form').addEventListener('submit', async e => {
  e.preventDefault();
  const f = e.target;
  const svc = state.services[f.app.value] || {};
  const body = {
    app: f.app.value, slug: f.slug.value, hostname: f.hostname.value || (f.slug.value + '.lan'),
    cores: Number(f.cores.value), memory_mb: Number(f.memory_mb.value), disk_gb: Number(f.disk_gb.value),
    pve_node: f.pve_node.value || null, status: 'planned', deploy: true,
    autogrow_enabled: f.autogrow_enabled.checked,
    autogrow_threshold: Number(f.autogrow_threshold.value), autogrow_increment_gb: Number(f.autogrow_increment_gb.value),
    restore_from_backup: f.restore_from_backup.checked
  };
  if (svc.webui_auth) {
    const cfg = {};
    const uname = f.webui_username.value.trim();
    const pwd = f.webui_password.value;
    if (uname) cfg.webui_username = uname;
    if (pwd) cfg.webui_password = pwd;
    if (svc.webui_auth === 'qbittorrent' && !pwd && !state.settings.webui_default_password_set) {
      alert('Set a WebUI password for qBittorrent (or set a default WebUI password in Settings).');
      return;
    }
    if (svc.webui_auth === 'qbittorrent') cfg.default_download_client = f.default_download_client.checked;
    if (Object.keys(cfg).length) body.config = cfg;
  }
  try {
    await api('/api/instances', { method:'POST', headers:{'content-type':'application/json'}, body: JSON.stringify(body) });
    $('#deploy-modal').classList.add('hidden');
    refresh();
  } catch (err) { alert('Deploy failed: ' + err.message); }
});
window.deployInst = async (slug) => {
  try {
    await api('/api/instances/' + encodeURIComponent(slug) + '/deploy', { method: 'POST' });
    refresh();
  } catch (e) { alert('Deploy failed: ' + e.message); }
};
window.copyText = async (v) => {
  try { await navigator.clipboard.writeText(v); }
  catch (e) { window.prompt('Copy:', v); }
};
window.syncServices = async () => {
  const btn = $('#sync-services-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Syncing…'; }
  try {
    await api('/api/autoconfigure', { method: 'POST' });
    setTimeout(() => refresh().catch(() => {}), 1500);
  } catch (e) {
    alert('Sync failed: ' + e.message);
  } finally {
    setTimeout(() => { if (btn) { btn.disabled = false; btn.textContent = 'Sync services now'; } }, 2500);
  }
};
window.openEdit = function(slug) {
  const inst = state.instances.find(i => i.slug === slug);
  if (!inst) return;
  const f = $('#edit-form');
  f.reset();
  f.slug.value = inst.slug;
  f.cores.value = inst.cores;
  f.memory_mb.value = inst.memory_mb;
  f.disk_gb.value = inst.disk_gb;
  f.autogrow_enabled.checked = !!inst.autogrow_enabled;
  f.autogrow_threshold.value = inst.autogrow_threshold || 90;
  f.autogrow_increment_gb.value = inst.autogrow_increment_gb || 0.5;
  const keySet = !!(inst.config && inst.config.api_key);
  f.api_key.value = '';
  f.api_key.placeholder = keySet ? 'configured (leave blank to keep)' : 'not set — required for manual backups';
  const svc = state.services[inst.app] || {};
  const isQbt = svc.webui_auth === 'qbittorrent';
  $('#edit-default-download-row').classList.toggle('hidden', !isQbt);
  if (isQbt) f.default_download_client.checked = !(inst.config && inst.config.default_download_client === false);
  const webuiRow = $('#edit-webui-fields');
  if (svc.webui_auth) {
    webuiRow.classList.remove('hidden');
    f.webui_username.value = inst.webui_username || state.settings.webui_default_username || 'admin';
    f.webui_password.value = '';
    f.webui_password.placeholder = inst.webui_password_set ? 'configured (leave blank to keep)' : (state.settings.webui_default_password_set ? 'blank keeps default from Settings' : 'set a password');
  } else {
    webuiRow.classList.add('hidden');
    f.webui_username.value = '';
    f.webui_password.value = '';
  }
  $('#edit-title').textContent = 'Settings · ' + inst.slug;
  $('#edit-note').textContent = '';
  $('#edit-modal').classList.remove('hidden');
};
$('#edit-close').onclick = () => $('#edit-modal').classList.add('hidden');
$('#edit-form').addEventListener('submit', async e => {
  e.preventDefault();
  const f = e.target;
  const body = {
    cores: Number(f.cores.value), memory_mb: Number(f.memory_mb.value), disk_gb: Number(f.disk_gb.value),
    autogrow_enabled: f.autogrow_enabled.checked,
    autogrow_threshold: Number(f.autogrow_threshold.value),
    autogrow_increment_gb: Number(f.autogrow_increment_gb.value),
  };
  const key = f.api_key.value.trim();
  if (key) body.config = { api_key: key };
  const inst = state.instances.find(i => i.slug === f.slug.value);
  const svc = (inst && state.services[inst.app]) || {};
  const isQbt = svc.webui_auth === 'qbittorrent';
  if (isQbt) {
    body.config = { ...(body.config || {}), default_download_client: f.default_download_client.checked };
  }
  let webuiChanged = false;
  if (svc.webui_auth) {
    const cfg = { ...(body.config || {}) };
    const uname = f.webui_username.value.trim();
    const origUname = (inst.webui_username || state.settings.webui_default_username || 'admin').trim();
    const pwd = f.webui_password.value;
    if (uname && uname !== origUname) cfg.webui_username = uname;
    if (pwd) cfg.webui_password = pwd;
    if (uname !== origUname || pwd) { body.config = cfg; webuiChanged = true; }
  }
  try {
    await api('/api/instances/' + encodeURIComponent(f.slug.value), {
      method: 'PATCH', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body)
    });
    $('#edit-modal').classList.add('hidden');
    if (webuiChanged) alert('Saved. Reboot the instance to apply WebUI credential changes.');
    refresh();
  } catch (err) { alert('Save failed: ' + err.message); }
});
window.backup = async (slug) => {
  try {
    const r = await api('/api/instances/' + encodeURIComponent(slug) + '/backup', { method: 'POST' });
    alert('Backup created: ' + (r.backup ? r.backup.name : 'ok'));
    refresh();
  } catch (e) { alert('Backup failed: ' + e.message); }
};
window.power = async (slug, action) => {
  try { await api(`/api/instances/${slug}/${action}`, { method:'POST' }); refresh(); }
  catch (e) { alert(action + ' failed: ' + e.message); }
};
window.removeInst = async (slug) => {
  if (!confirm('Remove instance ' + slug + ' and delete its LXC from Proxmox? This cannot be undone.')) return;
  try {
    const r = await api(`/api/instances/${slug}`, { method:'DELETE' });
    alert(r.lxc_deleted ? 'Instance removed and LXC deleted.' : 'Instance removed (no LXC was linked).');
    refresh();
  } catch (e) { alert('Remove failed: ' + e.message); }
};
$('#settings-form').addEventListener('submit', async e => {
  e.preventDefault();
  const f = e.target;
  const body = {};
  for (const k of ['pve_url','pve_node','domain','host_media_root','host_scratch_root','host_backup_root','pve_token_id','pve_token_secret','pve_root_password','webui_default_username','webui_default_password']) {
    const v = f[k].value.trim();
    if (k === 'pve_token_secret' && !v) continue;
    if (k === 'pve_root_password' && !v) continue;
    if (k === 'webui_default_password' && !v) continue;
    if (k === 'pve_token_id' && state.settings.pve_token_id_set && !v) continue;
    body[k] = v;
  }
  try { await api('/api/settings', { method:'PUT', headers:{'content-type':'application/json'}, body: JSON.stringify(body) });
    f.pve_token_secret.value = ''; f.pve_root_password.value = ''; f.webui_default_password.value = ''; refresh();
  } catch (err) { alert('Settings failed: ' + err.message); }
});
refresh().catch(e => { $('#health-pill').textContent = 'error'; console.error(e); });
setInterval(() => refresh().catch(() => {}), 5000);
