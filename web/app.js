async function getJSON(url, opts) { const r = await fetch(url, opts); if (!r.ok) throw new Error(await r.text()); return r.json(); }

async function refresh() {
  const health = await getJSON('/api/health');
  const hp = document.getElementById('health-pill');
  hp.textContent = health.ok ? 'online' : 'offline';
  hp.className = 'pill ' + (health.ok ? 'ok' : 'err');

  const { services, mounts } = await getJSON('/api/catalog');
  const { instances } = await getJSON('/api/instances');

  document.getElementById('stats').innerHTML = `
    <div class="card"><div class="label">Services</div><div class="value">${Object.keys(services).length}</div></div>
    <div class="card"><div class="label">Deployed instances</div><div class="value">${instances.length}</div></div>
    <div class="card"><div class="label">Mount points</div><div class="value">${Object.keys(mounts).length}</div></div>
    <div class="card"><div class="label">Backup store</div><div class="value" style="font-size:13px;color:#8fa3ba">${health.backup_root}</div></div>`;

  document.getElementById('services').innerHTML = Object.entries(services).map(([id, s]) => `
    <div class="svc"><h3>${s.name}</h3><p>${s.description}</p><span class="tag">port ${s.web_port}</span></div>`).join('');

  document.getElementById('instances').innerHTML = instances.length ? instances.map(i => `
    <div class="svc"><h3>${i.slug}</h3><p>${i.app} · ${i.status}</p><span class="tag">${i.hostname}</span></div>`).join('')
    : '<div class="empty">No instances yet — use the installer to deploy an app.</div>';
}

refresh().catch(e => { document.getElementById('health-pill').textContent = 'error'; console.error(e); });
setInterval(() => refresh().catch(() => {}), 10000);
