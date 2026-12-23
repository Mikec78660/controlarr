const $ = (s, el=document) => el.querySelector(s);
async function api(url, opts={}) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}
function mb(bytes) { if (!bytes) return '0 B'; const u=['B','KB','MB','GB','TB']; let i=0; let v=bytes; while (v>=1024 && i<u.length-1) { v/=1024; i++; } return v.toFixed(i?1:0)+' '+u[i]; }
let state = { services:{}, mounts:{}, instances:[], backups:[], settings:{}, nodes:[] };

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

  const [cat, inst, bk, st, pn] = await Promise.all([
    api('/api/catalog'), api('/api/instances'), api('/api/backups'), api('/api/settings'),
    api('/api/pve/nodes').catch(() => ({ nodes: [] }))
  ]);
  state = { services: cat.services, mounts: cat.mounts, instances: inst.instances, backups: bk.backups, settings: st, nodes: pn.nodes || [] };

  const running = state.instances.filter(i => i.status === 'running').length;
  const backupCount = state.backups.length;
  $('#stats').innerHTML = `
    <div class="card"><div class="label">Services</div><div class="value">${Object.keys(state.services).length}</div></div>
    <div class="card"><div class="label">Instances</div><div class="value">${state.instances.length}</div></div>
    <div class="card"><div class="label">Running</div><div class="value">${running}</div></div>
    <div class="card"><div class="label">Backup sets</div><div class="value">${backupCount}</div></div>
    <div class="card"><div class="label">Backup store</div><div class="value" style="font-size:13px;color:#8fa3ba">${health.backup_root}</div></div>`;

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
    const cls = i.status === 'running' ? 'green' : (i.status === 'stopped' ? 'red' : '');
    const svc = state.services[i.app] || {};
    return `<div class="svc">
      <h3>${i.slug}</h3>
      <p>${svc.name || i.app} · ${i.hostname}</p>
      <div class="meta">
        <span class="tag ${cls}">${i.status}</span>
        <span class="tag">${i.cores} vCPU · ${i.memory_mb} MB · ${i.disk_gb} GB</span>
        ${i.autogrow_enabled ? '<span class="tag">autogrow</span>' : ''}
      </div>
      <div class="svc-actions">
        <button onclick="power('${i.slug}','start')">Start</button>
        <button onclick="power('${i.slug}','stop')">Stop</button>
        <button onclick="power('${i.slug}','reboot')">Reboot</button>
        <button class="danger" onclick="removeInst('${i.slug}')">Remove</button>
      </div>
    </div>`;
  }).join('') : '<div class="empty">No instances yet — deploy a service above.</div>';

  $('#backup-list').innerHTML = state.backups.length ? state.backups.map(b => `
    <div class="list-row"><span><strong>${b.slug}</strong><br><span class="sub">${b.path}</span></span>
    <span class="sub">${b.files} files · ${mb(b.bytes)}</span></div>`).join('')
    : '<div class="empty">No backups in the backup store yet.</div>';

  const f = $('#settings-form');
  for (const k of ['pve_url','pve_node','domain']) if (document.activeElement?.name !== k) f[k].value = state.settings[k] || '';
  if (document.activeElement?.name !== 'pve_token_id') f.pve_token_id.placeholder = state.settings.pve_token_id_set ? 'configured (leave blank to keep)' : 'root@pam!controlarr';
  if (document.activeElement?.name !== 'pve_token_secret') f.pve_token_secret.placeholder = state.settings.pve_token_secret_set ? 'configured (leave blank to keep)' : 'token secret';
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
  $('#deploy-title').textContent = 'Deploy ' + s.name;
  $('#restore-row').classList.add('hidden');
  f.restore_from_backup.checked = false;
  $('#deploy-note').textContent = '';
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
  const body = {
    app: f.app.value, slug: f.slug.value, hostname: f.hostname.value || (f.slug.value + '.lan'),
    cores: Number(f.cores.value), memory_mb: Number(f.memory_mb.value), disk_gb: Number(f.disk_gb.value),
    pve_node: f.pve_node.value || null, status: 'planned',
    autogrow_enabled: f.autogrow_enabled.checked,
    autogrow_threshold: Number(f.autogrow_threshold.value), autogrow_increment_gb: Number(f.autogrow_increment_gb.value),
    restore_from_backup: f.restore_from_backup.checked
  };
  try { await api('/api/instances', { method:'POST', headers:{'content-type':'application/json'}, body: JSON.stringify(body) });
    $('#deploy-modal').classList.add('hidden'); refresh();
  } catch (err) { alert('Deploy save failed: ' + err.message); }
});
window.power = async (slug, action) => {
  try { await api(`/api/instances/${slug}/${action}`, { method:'POST' }); refresh(); }
  catch (e) { alert(action + ' failed: ' + e.message); }
};
window.removeInst = async (slug) => {
  if (!confirm('Remove instance ' + slug + ' from controlarr? (the LXC is not deleted)')) return;
  try { await api(`/api/instances/${slug}`, { method:'DELETE' }); refresh(); } catch (e) { alert(e.message); }
};
$('#settings-form').addEventListener('submit', async e => {
  e.preventDefault();
  const f = e.target;
  const body = {};
  for (const k of ['pve_url','pve_node','domain','pve_token_id','pve_token_secret']) {
    const v = f[k].value.trim();
    if (k === 'pve_token_secret' && !v) continue;
    if (k === 'pve_token_id' && state.settings.pve_token_id_set && !v) continue;
    body[k] = v;
  }
  try { await api('/api/settings', { method:'PUT', headers:{'content-type':'application/json'}, body: JSON.stringify(body) });
    f.pve_token_secret.value = ''; refresh();
  } catch (err) { alert('Settings failed: ' + err.message); }
});
refresh().catch(e => { $('#health-pill').textContent = 'error'; console.error(e); });
setInterval(() => refresh().catch(() => {}), 10000);
