/* ==========================================================================
   AtmoSync Control Deck — front end

   Charts are hand-drawn SVG rather than a charting library, for two reasons:
   the recorder tape needs per-segment colouring that most libraries make
   awkward, and the page then has no runtime dependency that can fail to
   load while the project is being demonstrated.
   ========================================================================== */

const IDEAL_LOW = 4.0;
const IDEAL_HIGH = 7.0;
const SVG_NS = 'http://www.w3.org/2000/svg';

let selected = null;
let streaming = false;
let busy = false;

const $ = (id) => document.getElementById(id);

/* ---------- helpers ---------- */

function thermalColour(temp) {
  if (temp < IDEAL_LOW) return 'var(--cold)';
  if (temp <= IDEAL_HIGH) return 'var(--ideal)';
  if (temp <= IDEAL_HIGH + 3) return 'var(--warn)';
  return 'var(--crit)';
}

function tierColour(tier) {
  return { GOOD: 'var(--ideal)', DEGRADING: 'var(--warn)', CRITICAL: 'var(--crit)' }[tier] || 'var(--steel)';
}

function el(name, attrs = {}) {
  const node = document.createElementNS(SVG_NS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

function toast(message) {
  const t = $('toast');
  t.textContent = message;
  t.classList.add('show');
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => t.classList.remove('show'), 3200);
}

async function api(path, options) {
  const res = await fetch(path, options);
  return res.json();
}

async function post(path, body) {
  return api(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
}

/* ---------- the recorder tape (signature element) ---------- */

function drawTape(svg, temps) {
  svg.replaceChildren();
  if (!temps || temps.length < 2) return;

  const W = 300, H = 62, pad = 4;
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.setAttribute('preserveAspectRatio', 'none');

  const lo = Math.min(2, ...temps) - 0.6;
  const hi = Math.max(11, ...temps) + 0.6;
  const x = (i) => pad + (i / (temps.length - 1)) * (W - pad * 2);
  const y = (t) => H - pad - ((t - lo) / (hi - lo)) * (H - pad * 2);

  // The ideal storage lane, shaded like the target zone printed on a
  // thermograph tape.
  svg.appendChild(el('rect', {
    x: 0, y: y(IDEAL_HIGH), width: W, height: Math.max(1, y(IDEAL_LOW) - y(IDEAL_HIGH)),
    fill: 'rgba(15,138,95,0.13)',
  }));
  [IDEAL_LOW, IDEAL_HIGH].forEach((t) => {
    svg.appendChild(el('line', {
      x1: 0, y1: y(t), x2: W, y2: y(t),
      stroke: 'rgba(15,138,95,0.42)', 'stroke-width': 0.7, 'stroke-dasharray': '3 3',
    }));
  });

  // Each segment carries the colour of the temperature it represents, so
  // the excursion is visible as a colour change, not just a shape change.
  for (let i = 1; i < temps.length; i++) {
    svg.appendChild(el('line', {
      x1: x(i - 1), y1: y(temps[i - 1]), x2: x(i), y2: y(temps[i]),
      stroke: thermalColour(temps[i]), 'stroke-width': 1.9,
      'stroke-linecap': 'round', 'vector-effect': 'non-scaling-stroke',
    }));
  }

  const last = temps[temps.length - 1];
  svg.appendChild(el('circle', {
    cx: x(temps.length - 1), cy: y(last), r: 2.6, fill: thermalColour(last),
  }));
}

/* ---------- detail charts ---------- */

function axes(svg, W, H, m) {
  svg.appendChild(el('rect', {
    x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b,
    fill: 'none', stroke: 'var(--steel-soft)', 'stroke-width': 1,
  }));
}

function label(svg, x, y, text, anchor = 'end') {
  const n = el('text', {
    x, y, 'text-anchor': anchor,
    'font-family': 'JetBrains Mono, monospace', 'font-size': 10, fill: 'var(--muted)',
  });
  n.textContent = text;
  svg.appendChild(n);
}

function drawQuality(points) {
  const svg = $('chart-quality');
  svg.replaceChildren();
  const W = 900, H = 210, m = { t: 14, r: 16, b: 26, l: 44 };
  if (!points.length) return;

  const x = (i) => m.l + (points.length === 1 ? 0 : (i / (points.length - 1)) * (W - m.l - m.r));
  const y = (v) => m.t + (1 - v / 100) * (H - m.t - m.b);

  axes(svg, W, H, m);
  [0, 40, 70, 100].forEach((v) => {
    svg.appendChild(el('line', {
      x1: m.l, y1: y(v), x2: W - m.r, y2: y(v),
      stroke: 'var(--steel-soft)', 'stroke-width': 1, 'stroke-dasharray': v === 0 || v === 100 ? '0' : '3 4',
    }));
    label(svg, m.l - 8, y(v) + 3.5, `${v}%`);
  });

  // Tier thresholds are what the model actually decides on, so they get
  // drawn as bands rather than left implicit.
  svg.appendChild(el('rect', { x: m.l, y: y(100), width: W - m.l - m.r, height: y(70) - y(100), fill: 'rgba(15,138,95,0.07)' }));
  svg.appendChild(el('rect', { x: m.l, y: y(70), width: W - m.l - m.r, height: y(40) - y(70), fill: 'rgba(199,122,8,0.07)' }));
  svg.appendChild(el('rect', { x: m.l, y: y(40), width: W - m.l - m.r, height: y(0) - y(40), fill: 'rgba(179,40,58,0.07)' }));

  const d = points.map((p, i) => `${i ? 'L' : 'M'}${x(i)},${y(p.quality_remaining_pct)}`).join(' ');
  svg.appendChild(el('path', {
    d: `${d} L${x(points.length - 1)},${y(0)} L${x(0)},${y(0)} Z`,
    fill: 'rgba(12,23,32,0.06)',
  }));
  svg.appendChild(el('path', {
    d, fill: 'none', stroke: 'var(--ink)', 'stroke-width': 2,
    'stroke-linejoin': 'round', 'vector-effect': 'non-scaling-stroke',
  }));

  const lastPoint = points[points.length - 1];
  svg.appendChild(el('circle', {
    cx: x(points.length - 1), cy: y(lastPoint.quality_remaining_pct),
    r: 4, fill: 'var(--ink)',
  }));
  label(svg, W - m.r, H - 7, `reading ${lastPoint.reading_seq}`);
  label(svg, m.l, H - 7, 'reading 1', 'start');
}

function drawTemperature(points) {
  const svg = $('chart-temp');
  svg.replaceChildren();
  const W = 900, H = 210, m = { t: 14, r: 16, b: 26, l: 44 };
  if (!points.length) return;

  const temps = points.map((p) => p.temperature_c);
  const lo = Math.min(0, ...temps);
  const hi = Math.max(12, ...temps) + 0.5;
  const x = (i) => m.l + (points.length === 1 ? 0 : (i / (points.length - 1)) * (W - m.l - m.r));
  const y = (v) => m.t + (1 - (v - lo) / (hi - lo)) * (H - m.t - m.b);

  axes(svg, W, H, m);

  svg.appendChild(el('rect', {
    x: m.l, y: y(IDEAL_HIGH), width: W - m.l - m.r, height: y(IDEAL_LOW) - y(IDEAL_HIGH),
    fill: 'rgba(15,138,95,0.15)',
  }));
  [IDEAL_LOW, IDEAL_HIGH].forEach((t) => {
    svg.appendChild(el('line', {
      x1: m.l, y1: y(t), x2: W - m.r, y2: y(t),
      stroke: 'rgba(15,138,95,0.5)', 'stroke-width': 1, 'stroke-dasharray': '4 4',
    }));
    label(svg, m.l - 8, y(t) + 3.5, `${t}°`);
  });
  label(svg, m.l - 8, y(hi) + 10, `${hi.toFixed(0)}°`);

  for (let i = 1; i < points.length; i++) {
    svg.appendChild(el('line', {
      x1: x(i - 1), y1: y(temps[i - 1]), x2: x(i), y2: y(temps[i]),
      stroke: thermalColour(temps[i]), 'stroke-width': 2,
      'stroke-linecap': 'round', 'vector-effect': 'non-scaling-stroke',
    }));
  }

  // Door-open events are the human-caused excursions, worth marking.
  points.forEach((p, i) => {
    if (p.door_status === 'OPEN') {
      svg.appendChild(el('circle', { cx: x(i), cy: y(temps[i]), r: 3, fill: 'var(--warn)' }));
    }
  });
}

/* ---------- fleet ---------- */

function unitCard(c) {
  const quality = c.quality_remaining_pct;
  const tier = c.quality_tier || 'NONE';
  const doorOpen = c.door_status === 'OPEN';
  const tempClass = c.temperature > IDEAL_HIGH ? 'hot' : (c.temperature < IDEAL_LOW ? 'cool' : '');

  const node = document.createElement('div');
  node.className = 'unit' + (c.container_id === selected ? ' selected' : '');
  node.dataset.id = c.container_id;
  node.tabIndex = 0;
  node.setAttribute('role', 'button');
  node.setAttribute('aria-label', `Container ${c.container_id}, ${tier.toLowerCase()}`);

  node.innerHTML = `
    <div class="unit-head">
      <div>
        <div class="unit-id">${c.container_id}</div>
        <div class="unit-profile">${c.profile} &middot; ${c.readings} readings</div>
      </div>
      <div class="tier tier-${tier}">${tier === 'NONE' ? 'Not modelled' : tier}</div>
    </div>

    <div class="quality-row">
      <div class="quality-num" style="color:${tierColour(tier)}">${quality != null ? quality.toFixed(1) : '--'}</div>
      <div class="quality-cap">% quality left</div>
    </div>
    <div class="bar"><i style="width:${quality != null ? quality : 0}%;background:${tierColour(tier)}"></i></div>

    <svg class="tape"></svg>
    <div class="tape-cap"><span>Temperature trace</span><span>last ${c.temp_trace.length}</span></div>

    <div class="unit-metrics">
      <div>
        <div class="metric-cap">Temp</div>
        <div class="metric-val ${tempClass}">${c.temperature}&deg;</div>
      </div>
      <div>
        <div class="metric-cap">Humid</div>
        <div class="metric-val">${Math.round(c.humidity)}%</div>
      </div>
      <div>
        <div class="metric-cap">Vibr</div>
        <div class="metric-val">${c.vibration}</div>
      </div>
      <div>
        <div class="metric-cap">Doors</div>
        <div class="metric-val ${doorOpen ? 'open' : ''}">${doorOpen ? 'Open' : 'Shut'}</div>
      </div>
    </div>`;

  drawTape(node.querySelector('.tape'), c.temp_trace);

  const choose = () => selectUnit(c.container_id);
  node.addEventListener('click', choose);
  node.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); choose(); }
  });
  return node;
}

async function loadFleet() {
  const data = await api('/api/fleet');
  const wrap = $('fleet');

  if (!data.ok || !data.containers.length) {
    wrap.innerHTML = '<div class="empty"><b>No containers reporting</b>Start the stream to bring the fleet online.</div>';
    return;
  }

  wrap.replaceChildren(...data.containers.map(unitCard));

  if (!selected || !data.containers.some((c) => c.container_id === selected)) {
    // Default to the container in the worst shape - that's the one the
    // operator needs to look at.
    const worst = [...data.containers].sort(
      (a, b) => (a.quality_remaining_pct ?? 101) - (b.quality_remaining_pct ?? 101)
    )[0];
    selectUnit(worst.container_id);
  }
}

async function selectUnit(id) {
  selected = id;
  document.querySelectorAll('.unit').forEach((u) => u.classList.toggle('selected', u.dataset.id === id));
  $('detail-id').textContent = id;

  const data = await api(`/api/history/${id}`);
  drawQuality(data.points || []);
  drawTemperature(data.points || []);
}

/* ---------- arbitrage ---------- */

function money(v) {
  // Sign goes outside the symbol: -₹2.78, not ₹-2.78.
  const n = Number(v);
  return `${n < 0 ? '-' : ''}₹${Math.abs(n).toFixed(2)}`;
}

async function loadArbitrage() {
  const data = await api('/api/arbitrage');
  const body = $('matrix');

  if (!data.ok || !data.rows.length) {
    body.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--muted);padding:28px">Build the models to score routes.</td></tr>';
    return;
  }

  body.innerHTML = data.rows.map((r) => {
    const go = r.reroute_recommended === 1;
    const adv = r.price_advantage_per_kg;
    return `<tr class="${go ? 'go' : ''}">
      <td>${r.container_id}</td>
      <td><span class="tier tier-${r.quality_tier}">${r.quality_remaining_pct.toFixed(1)}%</span></td>
      <td>${r.market_name}</td>
      <td>${money(r.price_per_kg)}</td>
      <td class="${adv > 0 ? 'pos' : adv < 0 ? 'neg' : ''}">${adv > 0 ? '+' : ''}${money(adv)}</td>
      <td class="${r.net_arbitrage_value_per_kg > 0 ? 'pos' : 'neg'}">${money(r.net_arbitrage_value_per_kg)}</td>
      <td><span class="call-chip ${go ? 'go' : 'hold'}">${go ? 'Reroute' : 'Hold'}</span></td>
    </tr>`;
  }).join('');

  renderCall(data.best, data.calls || []);
}

function renderCall(best, calls) {
  const box = $('call');
  if (!best) {
    box.className = 'call idle';
    $('call-line').textContent = 'No reroute worth making';
    $('call-note').textContent =
      'Every container is either better off on its current route, or too far gone to recover the premium. The models are built and watching.';
    return;
  }

  box.className = 'call active';
  $('call-line').innerHTML =
    `Reroute <span class="id">${best.container_id}</span> to ${best.market_name} — <em>+${money(best.net_arbitrage_value_per_kg)}/kg</em>`;
  $('call-note').textContent =
    `${best.market_name} pays ${money(best.price_per_kg)} against ${money(best.primary_price_per_kg)} at Vashi. ` +
    `This container is holding ${best.quality_remaining_pct.toFixed(1)}% quality, so it can still capture most of that ` +
    `${money(best.price_advantage_per_kg)} gap.` +
    (calls.length > 1 ? ` ${calls.length - 1} other container${calls.length > 2 ? 's are' : ' is'} also worth diverting.` : '');
}

/* ---------- overview + status ---------- */

async function loadOverview() {
  const o = await api('/api/overview');
  const atRisk = (o.tiers.DEGRADING || 0) + (o.tiers.CRITICAL || 0);

  $('stat-quality').innerHTML = o.avg_quality != null ? `${o.avg_quality}<small> %</small>` : '—';
  $('stat-risk').innerHTML = o.models_built
    ? `${atRisk}<small> of ${o.containers}</small>` : '—';
  $('stat-margin').innerHTML = o.recoverable_per_kg
    ? `₹${o.recoverable_per_kg.toFixed(0)}<small> /kg</small>` : '—';
  $('stat-modelled').innerHTML = `${o.readings}<small> rows</small>`;
}

async function loadStatus() {
  const s = await api('/api/status');
  streaming = s.pipeline.running;

  $('rd-readings').textContent = s.warehouse.readings;
  $('rd-transport').textContent = s.pipeline.transport || 'Idle';
  $('rd-stale').textContent = s.warehouse.models_built ? s.warehouse.stale_readings : 'all';

  const lamp = $('lamp');
  lamp.classList.toggle('on', streaming);
  $('lamp-text').textContent = streaming
    ? `Streaming · ${s.pipeline.ingested} stored · ${s.pipeline.rejected} rejected`
    : 'Stream idle';

  const btn = $('btn-stream');
  btn.textContent = streaming ? 'Stop stream' : 'Start stream';
  btn.className = streaming ? 'btn btn-live' : 'btn btn-primary';

  $('console').innerHTML = s.events.map((e) => `
    <div class="log-line ${e.level}">
      <span class="log-time">${e.at}</span>
      <span class="log-stage">${e.stage}</span>
      <span class="log-msg">${e.message}</span>
    </div>`).join('');
}

/* ---------- controls ---------- */

function setBusy(state) {
  busy = state;
  ['btn-stream', 'btn-build', 'btn-reset'].forEach((id) => { $(id).disabled = state; });
}

$('btn-stream').addEventListener('click', async () => {
  if (busy) return;
  setBusy(true);
  if (streaming) {
    await post('/api/pipeline/stop');
    toast('Stream stopped.');
  } else {
    const interval = parseFloat($('speed').value);
    const res = await post('/api/pipeline/start', { interval });
    toast(res.status.transport === 'KAFKA'
      ? 'Streaming through Kafka.'
      : 'Streaming through the in-process queue — no broker running.');
  }
  setBusy(false);
  refresh();
});

$('btn-build').addEventListener('click', async () => {
  if (busy) return;
  setBusy(true);
  $('btn-build').textContent = 'Building…';
  const res = await post('/api/transform/run');
  $('btn-build').textContent = 'Build models';
  setBusy(false);
  toast(res.ok
    ? `Models built via ${res.engine} in ${res.seconds}s.`
    : 'Model build failed — check the console.');
  refresh();
});

$('btn-reset').addEventListener('click', async () => {
  if (busy) return;
  if (!confirm('Clear all readings and drop the model tables?')) return;
  setBusy(true);
  await post('/api/pipeline/reset');
  selected = null;
  setBusy(false);
  toast('Data cleared.');
  refresh();
});

$('speed').addEventListener('change', async () => {
  if (!streaming) return;
  await post('/api/pipeline/stop');
  await post('/api/pipeline/start', { interval: parseFloat($('speed').value) });
  toast('Stream rate changed.');
  refresh();
});

/* ---------- loop ---------- */

async function refresh() {
  await Promise.all([loadStatus(), loadFleet(), loadArbitrage(), loadOverview()]);
}

refresh();
setInterval(() => { if (!busy) refresh(); }, 2000);
