/* QuickDrop front end. Plain JavaScript, no libraries, no third-party requests.
   User-supplied text is always inserted with textContent (never innerHTML). */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const main = $('#main');
let tariff = null;
let me = null;
let unread = 0;

// ---------- small helpers ----------
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value') el.value = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
}
const kes = n => 'KES ' + Number(n).toLocaleString('en-KE');
const LABELS = { open: 'Open for bids', awaiting_payment: 'Waiting for payment', in_progress: 'Paid, waiting for pick-up',
  picked_up: 'Picked up', completed: 'Completed', cancelled: 'Cancelled', disputed: 'In dispute',
  pending_payment: 'Waiting for payment', confirmed: 'Reserved', checked_in: 'Stored', collected: 'Collected', expired: 'Expired' };
const label = s => LABELS[s] || s;

function say(msg) { $('#alert').textContent = ''; $('#status').textContent = msg || ''; }
function fail(err) { $('#status').textContent = ''; $('#alert').textContent = err.message || String(err); window.scrollTo({ top: 0 }); }
function clearMsgs() { $('#status').textContent = ''; $('#alert').textContent = ''; }
// Messages that must survive a page change (the router clears messages when it renders a new page).
let pending = null;
function goto(hash, msg) { pending = msg || null; if (location.hash === hash) route(); else location.hash = hash; }

async function api(path, { method = 'GET', body, raw, file } = {}) {
  const headers = {};
  if (body) headers['Content-Type'] = 'application/json';
  if (file) headers['Content-Type'] = file.type || 'application/octet-stream';
  const token = sessionStorage.getItem('qd_session');
  if (token) headers.Authorization = 'Bearer ' + token;
  const res = await fetch(path, { method, headers, body: file || (body ? JSON.stringify(body) : undefined) });
  if (raw && res.ok) return res;
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) {
    if (res.status === 401 && token && !path.includes('/auth/')) { logout(true); }
    let msg = data && data.detail;
    if (Array.isArray(msg)) msg = msg.map(m => String(m.msg || '').replace(/^Value error, /, '')).join(' ');
    throw new Error(msg || 'Something went wrong. Please try again.');
  }
  return data;
}

// Starts an M-Pesa prompt and waits for Safaricom's answer (it can take up to a minute or two).
async function payFlow(url, slot, onSuccess) {
  const r = await api(url, { method: 'POST' });
  if (r.status === 'succeeded') { say('Payment received.'); return onSuccess(); }
  say(r.message);
  slot.replaceChildren(h('p', { class: 'guide' }, 'Waiting for M-Pesa. Check your phone and enter your M-Pesa PIN.'));
  for (let i = 0; i < 40; i++) {
    await new Promise(res => setTimeout(res, 3000));
    if (!document.body.contains(slot)) return;  // the person moved to another page
    const p = await api(`/api/payments/${r.payment_id}`);
    if (p.status === 'succeeded') { slot.replaceChildren(); say('Payment received.'); return onSuccess(); }
    if (p.status !== 'pending') { slot.replaceChildren(); fail(new Error(p.message || 'Payment was not completed.')); return; }
  }
  slot.replaceChildren(h('p', { class: 'guide' }, 'We have not heard back from M-Pesa yet. If you approved the payment it will appear here shortly. Reload this page to check.'));
}

function pinBox(title, value, note) {
  return h('div', { class: 'pin-box', role: 'group', 'aria-label': title }, h('p', {}, title), h('strong', {}, value), note ? h('p', { class: 'hint' }, note) : null);
}

function photoUpload(e, kind, done) {
  const id = `ph-${kind}-${e.id}`;
  const input = h('input', { type: 'file', accept: 'image/*', id, ...(kind === 'delivery' ? { capture: 'environment' } : {}) });
  const f = h('form', {}, h('label', { for: id }, kind === 'delivery' ? 'Photo of the delivered item (required)' : 'Photo when you collect the item (optional)'), input,
    h('div', { class: 'row' }, h('button', { class: 'btn secondary', type: 'submit' }, 'Upload photo')));
  f.addEventListener('submit', async ev => {
    ev.preventDefault(); clearMsgs();
    if (!input.files[0]) { fail(new Error('Choose a photo first.')); return; }
    try { await api(`/api/errands/${e.id}/photos?kind=${kind}`, { method: 'POST', file: input.files[0] }); say('Photo uploaded.'); input.value = ''; if (done) await done(); } catch (err) { fail(err); }
  });
  return f;
}

async function showPhotos(errandId, slot) {
  const list = await api(`/api/errands/${errandId}/photos`);
  if (!list.length) { slot.replaceChildren(h('p', {}, 'No photos yet.')); return; }
  const box = h('div', { class: 'photos' });
  for (const ph of list) {
    const res = await api(`/api/photos/${ph.photo_id}`, { raw: true });
    const url = URL.createObjectURL(await res.blob());
    const what = ph.kind === 'delivery' ? 'Delivery' : 'Pick-up';
    box.append(h('figure', {}, h('img', { src: url, alt: `${what} proof photo`, width: '240' }), h('figcaption', {}, `${what} photo, ${new Date(ph.taken_at).toLocaleString('en-KE')}`)));
  }
  slot.replaceChildren(box);
}

function chatPanel(errandId) {
  const log = h('div', { class: 'chat-log', role: 'log', 'aria-live': 'polite', 'aria-label': 'Messages', tabindex: '0' });
  const input = h('input', { type: 'text', maxlength: '500', id: `msg-${errandId}`, autocomplete: 'off', required: true });
  const form = h('form', { class: 'chat-form' }, h('label', { for: `msg-${errandId}` }, 'Message'), input, h('button', { class: 'btn', type: 'submit' }, 'Send'));
  let last = 0;
  async function load() {
    const rows = await api(`/api/errands/${errandId}/messages?after=${last}`);
    for (const m of rows) {
      last = m.id;
      log.append(h('p', { class: 'msg' + (m.mine ? ' mine' : '') }, h('strong', {}, m.from + ': '), m.body, ' ',
        h('time', { class: 'hint', datetime: m.at }, new Date(m.at).toLocaleTimeString('en-KE', { hour: '2-digit', minute: '2-digit' }))));
    }
    if (rows.length) log.scrollTop = log.scrollHeight;
  }
  form.addEventListener('submit', async ev => {
    ev.preventDefault(); clearMsgs();
    try { await api(`/api/errands/${errandId}/messages`, { method: 'POST', body: { body: input.value } }); input.value = ''; await load(); } catch (err) { fail(err); }
  });
  load().catch(fail);
  const timer = setInterval(() => { if (!document.body.contains(log)) { clearInterval(timer); return; } load().catch(() => {}); }, 5000);
  return h('div', { class: 'chat' }, h('p', { class: 'hint' }, 'Keep the conversation here. Never share your delivery PIN or password in a message.'), log, form);
}

function field(id, text, input, hint) {
  const hid = hint ? id + '-hint' : null;
  if (hid) input.setAttribute('aria-describedby', hid);
  input.id = id;
  return h('div', { class: 'field' }, h('label', { for: id }, text), input, hint ? h('p', { class: 'hint', id: hid }, hint) : null);
}
function check(id, content, checked = false) {
  return h('div', { class: 'check' }, h('input', { type: 'checkbox', id, ...(checked ? { checked: true } : {}) }), h('label', { for: id }, content));
}
function extLink(href, text) { return h('a', { href, target: '_blank', rel: 'noopener' }, text, h('span', { class: 'visually-hidden' }, ' (opens in a new tab)')); }
function btn(text, onclick, cls = '', attrs = {}) { return h('button', { type: 'button', class: 'btn ' + cls, onclick, ...attrs }, text); }
function money(x) { return h('strong', {}, kes(x)); }

function selectZones(id, text) {
  const s = h('select', {}, Object.entries(tariff.zones).map(([k, v]) => h('option', { value: k }, `Zone ${k}: ${v}`)));
  return field(id, text, s);
}

// ---------- session ----------
async function loadMe() {
  if (!sessionStorage.getItem('qd_session')) { me = null; return; }
  try { me = await api('/api/auth/me'); } catch { me = null; sessionStorage.removeItem('qd_session'); }
}
function logout(silent) {
  sessionStorage.removeItem('qd_session'); me = null; renderNav();
  goto('#/login', silent ? 'Your session has ended. Please log in again.' : 'You have been logged out.');
}
function homeFor(u) { return u.role === 'attendant' ? '#/attendant' : u.role === 'admin' ? '#/admin' : '#/errands'; }

function renderNav() {
  const items = [['#/', 'Home']];
  if (!me) items.push(['#/login', 'Log in'], ['#/register', 'Create account']);
  else {
    if (['customer', 'runner'].includes(me.role)) items.push(['#/errands', me.role === 'runner' ? 'Jobs' : 'Errands']);
    if (me.role === 'customer') items.push(['#/storage', 'Storage']);
    if (['attendant', 'admin'].includes(me.role)) items.push(['#/attendant', 'Depot desk']);
    if (me.role === 'admin') items.push(['#/admin', 'Admin']);
    items.push(['#/notifications', unread ? `Notifications (${unread})` : 'Notifications', unread ? `Notifications, ${unread} unread` : null], ['#/account', 'Account']);
  }
  const cur = location.hash || '#/';
  const ul = h('ul', {}, items.map(([href, text, aria]) => h('li', {}, h('a', { href, ...(aria ? { 'aria-label': aria } : {}), ...(cur === href ? { 'aria-current': 'page' } : {}) }, text))));
  if (me) ul.append(h('li', {}, h('button', { type: 'button', onclick: () => logout(false) }, 'Log out')));
  $('#nav').replaceChildren(ul);
}

// ---------- router ----------
const routes = {};
async function route() {
  clearMsgs();
  const hash = location.hash || '#/';
  const [, a, b] = hash.split('/');
  const key = a === 'legal' ? 'legal' : '/' + (a || '');
  const view = routes[key];
  renderNav();
  document.title = 'QuickDrop';
  refreshUnread();
  if (!view) { main.replaceChildren(h('h1', { tabindex: '-1' }, 'Page not found'), h('p', {}, h('a', { href: '#/' }, 'Go to the home page'))); }
  else {
    const guard = view.needs;
    if (guard && !me) { location.hash = '#/login'; return; }
    if (guard && guard.length && !guard.includes(me.role)) { main.replaceChildren(h('h1', { tabindex: '-1' }, 'Not available'), h('p', {}, 'This page is not available for your account type.')); }
    else { try { await view.render(b); } catch (e) { fail(e); } }
  }
  const h1 = $('h1', main);
  if (h1) { h1.setAttribute('tabindex', '-1'); document.title = h1.textContent + ' | QuickDrop'; h1.focus({ preventScroll: false }); }
  if (pending && !$('#alert').textContent) say(pending);
  pending = null;
}
const def = (path, render, needs) => { routes[path] = { render, needs }; };

// ---------- home ----------
def('/', async () => {
  const t = tariff.errand, s = tariff.storage;
  main.replaceChildren(
    h('section', { class: 'home-hero' },
      h('div', { class: 'hero-copy' },
        h('p', { class: 'eyebrow' }, 'QUICKDROP · NAIROBI CBD'),
        h('h1', {}, 'Move through your day. We’ll handle the little things.'),
        h('p', { class: 'hero-intro' }, 'Send something across town or leave your things somewhere safe while you get on with your day.'),
        h('div', { class: 'hero-actions' },
          h('a', { class: 'btn', href: me ? '#/errands' : '#/register' }, me && me.role === 'runner' ? 'Browse jobs' : 'Post an errand'),
          h('a', { class: 'btn secondary', href: me ? '#/storage' : '#/register' }, 'Find storage')),
        h('p', { class: 'hero-footnote' }, 'Errands and short-term storage, made for town.')),
      h('div', { class: 'hero-art', 'aria-hidden': 'true' },
        h('div', { class: 'art-sun' }),
        h('div', { class: 'art-route art-route-one' }),
        h('div', { class: 'art-route art-route-two' }),
        h('div', { class: 'art-stop art-stop-one' }),
        h('div', { class: 'art-stop art-stop-two' }),
        h('div', { class: 'delivery-card' },
          h('span', { class: 'delivery-overline' }, 'ON YOUR LIST'),
          h('strong', {}, 'Errand run'),
          h('span', { class: 'delivery-detail' }, 'Point A  →  Point B'),
          h('span', { class: 'delivery-chip' }, 'CBD')),
        h('div', { class: 'storage-note' }, 'Room for your day'))),
    h('div', { class: 'service-cards' },
      h('section', { class: 'service-card service-errands' },
        h('span', { class: 'service-number' }, '01 / ERRANDS'),
        h('h2', {}, 'One less thing on your list'),
        h('p', {}, 'Describe the task, say where it starts and ends, and name your price. You choose from the bids. Your payment is held until the person receiving the item gives the runner a PIN.'),
        h('a', { class: 'text-link', href: me ? '#/errands' : '#/register' }, me ? 'Go to errands' : 'Get started', h('span', { 'aria-hidden': 'true' }, ' →'))),
      h('section', { class: 'service-card service-storage' },
        h('span', { class: 'service-number' }, '02 / STORAGE'),
        h('h2', {}, 'A little room to breathe'),
        h('p', {}, 'Choose a depot, a unit size and how long you need. You see the exact fee before you pay and collect with a booking code and PIN.'),
        h('a', { class: 'text-link', href: me ? '#/storage' : '#/register' }, 'Explore storage', h('span', { 'aria-hidden': 'true' }, ' →')))),
    h('section', { class: 'pricing-section' },
      h('div', { class: 'pricing-heading' },
        h('p', { class: 'eyebrow' }, 'STRAIGHTFORWARD PRICING'),
        h('h2', {}, 'Know what it costs.')),
      h('ul', { class: 'price-notes' },
      h('li', {}, 'Errands: you pay the price you agree with the runner, ', h('strong', {}, `with ${t.customer_additional_fees_kes} extra fees`), '.'),
      h('li', {}, `QuickDrop keeps ${t.commission_percent_deducted_from_runner}% of the agreed price, taken from the runner's payout. Runners see their payout before they bid.`),
      h('li', {}, `Minimum errand price ${kes(t.price_floor_kes)}. Items up to ${t.max_weight_kg} kg.`),
      h('li', {}, 'Storage: fixed prices, shown in the table. Goods left past the paid period are charged at the daily rate for each started 24 hours.')),
      h('div', { class: 'table-wrap pricing-table' }, h('table', {},
      h('caption', {}, 'Storage prices'),
      h('thead', {}, h('tr', {}, ['Unit', 'Suits', 'Per 4 hours', 'Per day', 'Per week'].map(x => h('th', { scope: 'col' }, x)))),
      h('tbody', {}, Object.entries(s).map(([k, v]) => h('tr', {}, h('th', { scope: 'row' }, k[0].toUpperCase() + k.slice(1)), h('td', {}, v.suits), h('td', {}, kes(v.per_4h)), h('td', {}, kes(v.per_day)), h('td', {}, kes(v.per_week))))))),
      h('p', { class: 'hint' }, `Storage liability is limited to the value you declare, up to ${kes(tariff.storage_declared_value_cap_kes)}. See the Terms of Service.`))
  );
});

// ---------- auth ----------
def('/register', async () => {
  const f = h('form', { novalidate: true });
  const role = h('fieldset', {}, h('legend', {}, 'I want to'),
    h('div', { class: 'check' }, h('input', { type: 'radio', name: 'role', id: 'r-customer', value: 'customer', checked: true }), h('label', { for: 'r-customer' }, 'Post errands and book storage')),
    h('div', { class: 'check' }, h('input', { type: 'radio', name: 'role', id: 'r-runner', value: 'runner' }), h('label', { for: 'r-runner' }, 'Run errands and earn. Our team checks runners before they can bid.')));
  f.append(
    field('full_name', 'Full name', h('input', { type: 'text', autocomplete: 'name', required: true })),
    field('phone', 'Mobile phone number', h('input', { type: 'tel', autocomplete: 'tel', required: true, inputmode: 'tel' }), 'Used to log in and for M-Pesa. Example: 0712 345 678.'),
    field('password', 'Password', h('input', { type: 'password', autocomplete: 'new-password', required: true, minlength: '10' }), 'At least 10 characters.'),
    field('email', 'Email (optional)', h('input', { type: 'email', autocomplete: 'email' }), 'Only needed for email receipts or offers. You can leave it blank.'),
    role,
    h('fieldset', {}, h('legend', {}, 'Please confirm'),
      check('c-terms', ['I accept the ', extLink('#/legal/terms', 'Terms of Service'), '.']),
      check('c-privacy', ['I have read the ', extLink('#/legal/privacy', 'Privacy Policy'), '.']),
      check('c-18', 'I am 18 years old or older.')),
    h('fieldset', {}, h('legend', {}, 'Optional'),
      check('c-marketing', 'Send me offers and news by email. You can turn this off any time. This is not needed to use QuickDrop.')),
    h('div', { class: 'row' }, h('button', { class: 'btn', type: 'submit' }, 'Create account'), h('a', { href: '#/login' }, 'I already have an account')));
  f.addEventListener('submit', async ev => {
    ev.preventDefault(); clearMsgs();
    try {
      const r = await api('/api/auth/register', { method: 'POST', body: {
        full_name: $('#full_name').value, phone: $('#phone').value, password: $('#password').value,
        email: $('#email').value || null, role: f.querySelector('input[name=role]:checked').value,
        accept_terms: $('#c-terms').checked, accept_privacy: $('#c-privacy').checked, confirm_18_plus: $('#c-18').checked,
        marketing_email_opt_in: $('#c-marketing').checked } });
      sessionStorage.setItem('qd_session', r.token); me = r.user; goto(homeFor(me), 'Your account has been created.');
    } catch (e) { fail(e); }
  });
  main.replaceChildren(h('h1', {}, 'Create your account'), f);
});

def('/login', async () => {
  const f = h('form', {}, field('l-phone', 'Mobile phone number', h('input', { type: 'tel', autocomplete: 'tel', required: true })),
    field('l-pass', 'Password', h('input', { type: 'password', autocomplete: 'current-password', required: true })),
    h('div', { class: 'row' }, h('button', { class: 'btn', type: 'submit' }, 'Log in'), h('a', { href: '#/register' }, 'Create an account')));
  f.addEventListener('submit', async ev => {
    ev.preventDefault(); clearMsgs();
    try {
      const r = await api('/api/auth/login', { method: 'POST', body: { phone: $('#l-phone').value, password: $('#l-pass').value } });
      sessionStorage.setItem('qd_session', r.token); me = r.user; goto(homeFor(me));
    } catch (e) { fail(e); }
  });
  main.replaceChildren(h('h1', {}, 'Log in'), f);
});

// ---------- errands ----------
def('/errands', async () => { me.role === 'runner' ? await runnerView() : await customerView(); }, ['customer', 'runner']);

async function customerView() {
  const guide = h('p', { class: 'guide', 'aria-live': 'polite' }, 'Choose zones and weight to see a price guide.');
  const f = h('form', {});
  const zp = selectZones('pz', 'Pick-up area'), zd = selectZones('dz', 'Drop-off area');
  const w = field('weight', 'Approximate weight (kg)', h('input', { type: 'number', min: '0.1', max: String(tariff.errand.max_weight_kg), step: '0.1', value: '1', required: true }), `Up to ${tariff.errand.max_weight_kg} kg.`);
  const price = field('price', 'Your price (KES)', h('input', { type: 'number', min: String(tariff.errand.price_floor_kes), step: '10', required: true }), `Minimum ${kes(tariff.errand.price_floor_kes)}. Runners bid; you choose.`);
  f.append(field('title', 'What needs doing?', h('input', { type: 'text', maxlength: '120', required: true }), 'For example: Collect a parcel from the bus office.'),
    field('desc', 'Details (optional)', h('textarea', { maxlength: '500' }), 'Do not include passwords or card numbers.'),
    field('pickup', 'Pick-up place', h('input', { type: 'text', required: true }), 'Building, street or landmark.'),
    field('dropoff', 'Drop-off place', h('input', { type: 'text', required: true })), zp, zd, w, guide, price,
    check('c-items', ['The item is not on the ', extLink('#/legal/terms', 'prohibited items list'), '.']),
    h('div', { class: 'row' }, h('button', { class: 'btn', type: 'submit' }, 'Post errand')));
  async function refreshGuide() {
    try {
      const g = await api('/api/errands/quote', { method: 'POST', body: { pickup_zone: $('#pz').value, dropoff_zone: $('#dz').value, weight_kg: parseFloat($('#weight').value) || 1 } });
      guide.textContent = `Price guide: most offers are between ${kes(g.band_low)} and ${kes(g.band_high)}. Around ${kes(g.suggested)} is typical for this trip.`;
    } catch { guide.textContent = ''; }
  }
  ['pz', 'dz', 'weight'].forEach(id => $('#' + id, f).addEventListener('change', refreshGuide));
  f.addEventListener('submit', async ev => {
    ev.preventDefault(); clearMsgs();
    try {
      const r = await api('/api/errands', { method: 'POST', body: { title: $('#title').value, description: $('#desc').value, pickup_text: $('#pickup').value, dropoff_text: $('#dropoff').value,
        pickup_zone: $('#pz').value, dropoff_zone: $('#dz').value, weight_kg: parseFloat($('#weight').value), offered_price: parseInt($('#price').value, 10), confirm_allowed_items: $('#c-items').checked } });
      say(r.below_guide ? 'Errand posted. Your price is below the usual range, so it may take longer to get bids.' : 'Errand posted. Runners can now bid.');
      f.reset(); await refreshGuide(); await loadList();
    } catch (e) { fail(e); }
  });
  const list = h('div', { 'aria-live': 'polite' });
  async function loadList() {
    const rows = await api('/api/errands/mine');
    list.replaceChildren(...(rows.length ? rows.map(errandCard) : [h('p', {}, 'You have not posted any errands yet.')]));
  }
  main.replaceChildren(h('h1', {}, 'Errands'), h('h2', {}, 'Post an errand'), f, h('h2', {}, 'Your errands'), list);
  await refreshGuide(); await loadList();

  function errandCard(e) {
    const card = h('article', { class: 'card spaced' }, h('h3', {}, e.title),
      h('p', {}, h('span', { class: 'badge' }, label(e.status)), ' ', `Zone ${e.pickup_zone} to zone ${e.dropoff_zone}. Your price ${kes(e.offered_price)}.`));
    const actions = h('div', { class: 'row' }), extra = h('div', { 'aria-live': 'polite' });
    const wrap = fn => async () => { clearMsgs(); try { await fn(); } catch (err) { fail(err); } };
    if (e.status === 'open') {
      actions.append(btn(`View bids${e.bid_count ? ` (${e.bid_count})` : ''}`, wrap(async () => {
        const bids = await api(`/api/errands/${e.id}/bids`);
        extra.replaceChildren(bids.length ? h('ul', { class: 'plain' }, bids.map(b => h('li', { class: 'li-gap' },
          `${b.runner}: `, money(b.price), `. ${b.average_rating ? `Rating ${b.average_rating}/5 from ${b.rating_count}` : 'No ratings yet'}, ${b.completed_errands} completed. `,
          btn(`Accept ${kes(b.price)} bid from ${b.runner}`, wrap(async () => { await api(`/api/errands/${e.id}/accept`, { method: 'POST', body: { bid_id: b.bid_id } }); say('Bid accepted. Pay to confirm.'); await loadList(); }), 'secondary')))) : h('p', {}, 'No bids yet. Check again in a few minutes.'));
      }), 'secondary'));
    }
    if (e.status === 'awaiting_payment') {
      actions.append(btn(`Pay ${kes(e.agreed_price)} with M-Pesa`, wrap(() => payFlow(`/api/errands/${e.id}/pay`, extra, loadList))));
    }
    if (['in_progress', 'picked_up'].includes(e.status)) {
      actions.append(btn('Show delivery PIN', wrap(async () => { const r = await api(`/api/errands/${e.id}/pin`); extra.replaceChildren(pinBox('Delivery PIN', r.delivery_pin, r.message)); }), 'secondary'));
    }
    if (e.fees) card.append(h('p', {}, `Agreed price ${kes(e.fees.agreed_price)}. You pay ${kes(e.fees.customer_pays)} in total, with no extra fees. Runner: ${e.runner}.`));
    if (['open', 'awaiting_payment', 'in_progress'].includes(e.status)) {
      actions.append(btn('Cancel errand', wrap(async () => { const r = await api(`/api/errands/${e.id}/cancel`, { method: 'POST' }); say(r.refunded_kes ? `Cancelled. ${kes(r.refunded_kes)} is being refunded.` : 'Errand cancelled.'); await loadList(); }), 'secondary'));
    }
    if (e.photo_count) actions.append(btn(`View proof photos (${e.photo_count})`, wrap(() => showPhotos(e.id, extra)), 'secondary'));
    if (e.status !== 'open') actions.append(btn('Chat with runner', wrap(async () => extra.replaceChildren(chatPanel(e.id))), 'secondary'));
    if (['picked_up', 'completed'].includes(e.status)) actions.append(btn('Report a problem', wrap(async () => disputeForm(e, extra)), 'secondary'));
    if (e.status === 'completed') actions.append(btn('Rate the runner', wrap(async () => ratingForm(e, extra)), 'secondary'));
    card.append(actions, extra);
    return card;
  }
}

function ratingForm(e, slot) {
  const f = h('form', {}, field(`st-${e.id}`, 'Stars', h('select', {}, [5, 4, 3, 2, 1].map(n => h('option', { value: n }, `${n} out of 5`)))),
    field(`cm-${e.id}`, 'Comment (optional)', h('textarea', { maxlength: '500' })), h('button', { class: 'btn', type: 'submit' }, 'Save rating'));
  f.addEventListener('submit', async ev => { ev.preventDefault(); try { await api(`/api/errands/${e.id}/rating`, { method: 'POST', body: { stars: parseInt($(`#st-${e.id}`).value, 10), comment: $(`#cm-${e.id}`).value || null } }); say('Thank you. Your rating has been saved.'); f.remove(); } catch (err) { fail(err); } });
  slot.replaceChildren(f); $('select', f).focus();
}
function disputeForm(e, slot) {
  const f = h('form', {}, field(`dr-${e.id}`, 'What went wrong?', h('textarea', { maxlength: '500', required: true }), 'At least 10 characters. We reply within 24 hours.'), h('button', { class: 'btn', type: 'submit' }, 'Send'));
  f.addEventListener('submit', async ev => { ev.preventDefault(); try { const r = await api(`/api/errands/${e.id}/dispute`, { method: 'POST', body: { reason: $(`#dr-${e.id}`).value } }); say(r.message); f.remove(); } catch (err) { fail(err); } });
  slot.replaceChildren(f); $('textarea', f).focus();
}

async function runnerView() {
  if (!me.runner_verified) {
    main.replaceChildren(h('h1', {}, 'Jobs'), h('p', {}, 'Your runner account is waiting for verification by our team. You will be able to see and bid on errands once it is approved.')); return;
  }
  const openList = h('div', { 'aria-live': 'polite' }), mine = h('div', { 'aria-live': 'polite' });
  const rate = tariff.errand.commission_percent_deducted_from_runner / 100;
  const earn = p => p - Math.floor(p * rate + 0.5);
  async function load() {
    const [open, jobs] = await Promise.all([api('/api/errands/open'), api('/api/errands/mine')]);
    openList.replaceChildren(...(open.length ? open.map(e => {
      const g = e.price_guide, input = h('input', { type: 'number', min: String(g.floor), step: '10', value: e.offered_price, id: `bid-${e.id}`, 'aria-describedby': `bid-hint-${e.id}` });
      const hint = h('p', { class: 'hint', id: `bid-hint-${e.id}`, 'aria-live': 'polite' }, `You would receive ${kes(earn(e.offered_price))} after the ${tariff.errand.commission_percent_deducted_from_runner}% commission.`);
      input.addEventListener('input', () => { const v = parseInt(input.value, 10); hint.textContent = v ? `You would receive ${kes(earn(v))} after the ${tariff.errand.commission_percent_deducted_from_runner}% commission.` : ''; });
      const f = h('form', {}, h('label', { for: `bid-${e.id}` }, 'Your bid (KES)'), input, hint, e.my_bid ? h('p', {}, `You bid ${kes(e.my_bid)}.`) : h('button', { class: 'btn', type: 'submit' }, 'Place bid'));
      f.addEventListener('submit', async ev => { ev.preventDefault(); clearMsgs(); try { const r = await api(`/api/errands/${e.id}/bids`, { method: 'POST', body: { price: parseInt(input.value, 10) } }); say(`Bid placed. If accepted you receive ${kes(r.you_would_earn.runner_payout)}.`); await load(); } catch (err) { fail(err); } });
      return h('article', { class: 'card spaced' }, h('h3', {}, e.title), h('p', {}, `${e.pickup} to ${e.dropoff}. Zone ${e.pickup_zone} to ${e.dropoff_zone}, about ${e.weight_kg} kg. Customer's price ${kes(e.offered_price)}; usual range ${kes(g.band_low)} to ${kes(g.band_high)}.`), e.description ? h('p', {}, e.description) : null, f);
    }) : [h('p', {}, 'No open errands right now.')]));
    mine.replaceChildren(...(jobs.length ? jobs.map(e => {
      const card = h('article', { class: 'card spaced' }, h('h3', {}, e.title), h('p', {}, h('span', { class: 'badge' }, label(e.status)), ` ${e.pickup} to ${e.dropoff}.`));
      if (e.fees) card.append(h('p', {}, `Agreed ${kes(e.fees.agreed_price)}. After ${e.fees.commission_rate_percent}% commission (${kes(e.fees.platform_commission)}) you receive ${kes(e.fees.runner_payout)}.`));
      const slot = h('div', { 'aria-live': 'polite' });
      if (e.status === 'in_progress') card.append(photoUpload(e, 'pickup', load), btn('Mark as picked up', async () => { try { await api(`/api/errands/${e.id}/pickup`, { method: 'POST' }); await load(); } catch (err) { fail(err); } }));
      if (e.status === 'picked_up') {
        const f = h('form', {}, field(`pin-${e.id}`, 'Delivery PIN from the recipient', h('input', { type: 'text', inputmode: 'numeric', pattern: '[0-9]{6}', maxlength: '6', autocomplete: 'off', required: true }), '6 digits.'), h('button', { class: 'btn', type: 'submit' }, 'Complete delivery'));
        f.addEventListener('submit', async ev => { ev.preventDefault(); clearMsgs(); try { await api(`/api/errands/${e.id}/complete`, { method: 'POST', body: { pin: $(`#pin-${e.id}`).value } }); say('Delivery confirmed. Your payout has been sent to M-Pesa.'); await load(); } catch (err) { fail(err); } });
        card.append(h('p', {}, `Photos added: ${e.photo_count}.`), photoUpload(e, 'delivery', load), f, btn('Report a problem', () => disputeForm(e, slot), 'secondary'));
      }
      if (e.status === 'completed') card.append(btn('Rate the customer', () => ratingForm(e, slot), 'secondary'));
      if (!['cancelled'].includes(e.status)) card.append(btn('Chat with customer', () => slot.replaceChildren(chatPanel(e.id)), 'secondary'));
      card.append(slot); return card;
    }) : [h('p', {}, 'You have no jobs yet.')]));
  }
  main.replaceChildren(h('h1', {}, 'Jobs'), h('h2', {}, 'Open errands'), openList, h('h2', {}, 'Your jobs'), mine);
  await load();
}

// ---------- storage ----------
def('/storage', async () => {
  const depots = await api('/api/depots');
  const quote = h('p', { class: 'guide', 'aria-live': 'polite' }, '');
  const f = h('form', {});
  const dsel = h('select', {}, depots.map(d => h('option', { value: d.id }, `${d.name} (${d.opening_hours})`)));
  const avail = h('p', { class: 'hint', 'aria-live': 'polite' });
  const size = h('select', {}, Object.entries(tariff.storage).map(([k, v]) => h('option', { value: k }, `${k[0].toUpperCase() + k.slice(1)}: ${v.suits}`)));
  f.append(field('depot', 'Depot', dsel), avail, field('size', 'Unit size', size),
    field('hours', 'How many hours?', h('input', { type: 'number', min: '1', max: String(24 * 30), value: '4', required: true }), 'Up to 30 days (720 hours).'),
    field('declared', 'Value of your goods (KES)', h('input', { type: 'number', min: '0', max: String(tariff.storage_declared_value_cap_kes), value: '0' }), `Up to ${kes(tariff.storage_declared_value_cap_kes)}. This is the most we can compensate you if something is lost.`),
    field('items', 'What are you storing? (optional)', h('input', { type: 'text', maxlength: '300' })), quote,
    check('c-st', ['I am not storing anything on the ', extLink('#/legal/terms', 'prohibited items list'), '.']),
    h('div', { class: 'row' }, h('button', { class: 'btn', type: 'submit' }, 'Reserve unit')));
  const showAvail = () => { const d = depots.find(x => String(x.id) === dsel.value); avail.textContent = d ? `Free now: ${Object.entries(d.available).map(([k, v]) => `${v} ${k}`).join(', ')}. ${d.address}` : ''; };
  const refreshQuote = async () => { try { const q = await api('/api/storage/quote', { method: 'POST', body: { size: size.value, hours: parseInt($('#hours').value, 10) || 1 } }); quote.textContent = `Fee: ${kes(q.fee)}. No other charges.`; } catch { quote.textContent = ''; } };
  dsel.addEventListener('change', showAvail); size.addEventListener('change', refreshQuote); $('#hours', f).addEventListener('input', refreshQuote);
  const slot = h('div', { 'aria-live': 'polite' }), list = h('div', { 'aria-live': 'polite' });
  f.addEventListener('submit', async ev => {
    ev.preventDefault(); clearMsgs();
    try {
      const b = await api('/api/storage/bookings', { method: 'POST', body: { depot_id: parseInt(dsel.value, 10), size: size.value, hours: parseInt($('#hours').value, 10), declared_value: parseInt($('#declared').value, 10) || 0, items_description: $('#items').value, confirm_allowed_items: $('#c-st').checked } });
      slot.replaceChildren(h('div', { class: 'card' }, h('h3', {}, 'Unit held for 15 minutes'), h('p', {}, `${b.depot}, ${b.unit}. Fee ${kes(b.fee)}, no other charges.`),
        btn(`Pay ${kes(b.fee)} with M-Pesa`, async () => { clearMsgs(); try { await payFlow(`/api/storage/bookings/${b.id}/pay`, slot, async () => { await showAccess(b.id, slot); await loadList(); }); } catch (err) { fail(err); } })));
      await loadList();
    } catch (err) { fail(err); }
  });
  async function loadList() {
    const rows = await api('/api/storage/bookings/mine');
    list.replaceChildren(...(rows.length ? rows.map(b => {
      const c = h('article', { class: 'card spaced' }, h('h3', {}, `${b.depot}, ${b.unit}`), h('p', {}, h('span', { class: 'badge' }, label(b.status)), ` Code ${b.booking_code}. ${b.hours} hours, ${kes(b.fee)}.`));
      const row = h('div', { class: 'row' });
      if (['pending_payment', 'confirmed'].includes(b.status)) row.append(btn('Cancel booking', async () => { try { const r = await api(`/api/storage/bookings/${b.id}/cancel`, { method: 'POST' }); say(r.refunded_kes ? `Cancelled. ${kes(r.refunded_kes)} is being refunded.` : 'Booking cancelled.'); await loadList(); } catch (err) { fail(err); } }, 'secondary'));
      const sl = h('div', { 'aria-live': 'polite' });
      if (['confirmed', 'checked_in'].includes(b.status)) row.append(btn('Show booking code and PIN', async () => { try { await showAccess(b.id, sl); } catch (err) { fail(err); } }, 'secondary'));
      if (b.overstay_due) row.append(btn(`Pay ${kes(b.overstay_due)} for extra time`, async () => { try { await payFlow(`/api/storage/bookings/${b.id}/pay-overstay`, sl, loadList); } catch (err) { fail(err); } }));
      c.append(row, sl); return c;
    }) : [h('p', {}, 'You have no storage bookings yet.')]));
  }
  main.replaceChildren(h('h1', {}, 'Storage'), f, slot, h('h2', {}, 'Your bookings'), list);
  showAvail(); await refreshQuote(); await loadList();
}, ['customer']);

async function showAccess(bookingId, slot) {
  const r = await api(`/api/storage/bookings/${bookingId}/access`);
  slot.replaceChildren(h('div', { class: 'pin-box', role: 'group', 'aria-label': 'Booking code and PIN' }, h('p', {}, 'Booking code'), h('strong', {}, r.booking_code), h('p', {}, 'Access PIN'), h('strong', {}, r.access_pin), h('p', { class: 'hint' }, r.message)));
}

def('/attendant', async () => {
  const out = h('div', { 'aria-live': 'polite' });
  const ci = h('form', {}, field('ci-code', 'Booking code', h('input', { type: 'text', autocomplete: 'off', required: true })), h('button', { class: 'btn', type: 'submit' }, 'Check goods in'));
  ci.addEventListener('submit', async ev => { ev.preventDefault(); clearMsgs(); try { const r = await api('/api/storage/attendant/check-in', { method: 'POST', body: { booking_code: $('#ci-code').value } });
    out.replaceChildren(h('div', { class: 'card' }, h('h3', {}, `Put in ${r.unit} (${r.size})`), h('p', {}, `Customer ${r.customer}. Declared value ${kes(r.declared_value)}. ${r.items_description || ''}`), h('p', {}, r.reminder))); say('Checked in.'); } catch (e) { fail(e); } });
  const rl = h('form', {}, field('rl-code', 'Booking code', h('input', { type: 'text', autocomplete: 'off', required: true })), field('rl-pin', 'Customer PIN', h('input', { type: 'text', inputmode: 'numeric', pattern: '[0-9]{6}', maxlength: '6', autocomplete: 'off', required: true })), h('button', { class: 'btn', type: 'submit' }, 'Release goods'));
  rl.addEventListener('submit', async ev => { ev.preventDefault(); clearMsgs(); try { const r = await api('/api/storage/attendant/release', { method: 'POST', body: { booking_code: $('#rl-code').value, pin: $('#rl-pin').value } }); say(`Released from ${r.unit}.`); rl.reset(); } catch (e) { fail(e); } });
  main.replaceChildren(h('h1', {}, 'Depot desk'), h('h2', {}, 'Check in'), ci, out, h('h2', {}, 'Release'), rl);
}, ['attendant', 'admin']);

// ---------- admin ----------
def('/admin', async () => {
  const runners = await api('/api/admin/runners/pending'), disputes = await api('/api/admin/disputes');
  const rl = h('div', {}, runners.length ? runners.map(r => {
    const f = h('form', { class: 'card spaced' }, h('p', {}, `${r.name}, ${r.phone}`), field(`vr-${r.id}`, 'Verification reference (not an ID number)', h('input', { type: 'text', required: true, minlength: '3' }), 'For example the check ticket number.'), h('button', { class: 'btn', type: 'submit' }, 'Approve runner'));
    f.addEventListener('submit', async ev => { ev.preventDefault(); try { await api(`/api/admin/runners/${r.id}/verify`, { method: 'POST', body: { verification_ref: $(`#vr-${r.id}`).value } }); say('Runner approved.'); f.remove(); } catch (e) { fail(e); } });
    return f; }) : h('p', {}, 'No runners are waiting.'));
  const dl = h('div', {}, disputes.length ? disputes.map(d => h('article', { class: 'card spaced' }, h('p', {}, `Errand ${d.errand_id}: ${d.reason}`), h('div', { class: 'row' },
    btn('Refund customer', async () => { try { await api(`/api/admin/disputes/${d.id}/resolve`, { method: 'POST', body: { outcome: 'refund' } }); say('Refunded.'); route(); } catch (e) { fail(e); } }, 'secondary'),
    btn('Release to runner', async () => { try { await api(`/api/admin/disputes/${d.id}/resolve`, { method: 'POST', body: { outcome: 'release' } }); say('Released.'); route(); } catch (e) { fail(e); } }, 'secondary')))) : h('p', {}, 'No open disputes.'));
  const attention = await api('/api/admin/payments/attention');
  const pl = h('div', {}, attention.length ? attention.map(x => h('article', { class: 'card spaced' }, h('p', {}, `${x.purpose.replace('_', ' ')} for item ${x.ref_id}: ${kes(x.amount)} (${x.status}). ${x.reason || ''}`),
    x.status === 'failed' ? btn('Retry payout', async () => { try { await api(`/api/admin/payments/${x.payment_id}/retry`, { method: 'POST' }); say('Payout retried.'); route(); } catch (e) { fail(e); } }, 'secondary')
      : h('p', { class: 'hint' }, 'Pending for over 30 minutes. Check the M-Pesa statement before doing anything, to avoid paying twice.'))) : h('p', {}, 'No payments need attention.'));
  main.replaceChildren(h('h1', {}, 'Admin'), h('h2', {}, 'Payments needing attention'), pl, h('h2', {}, 'Runners waiting for approval'), rl, h('h2', {}, 'Open disputes'), dl);
}, ['admin']);

// ---------- account & privacy ----------
def('/account', async () => {
  const f = h('form', {}, field('a-name', 'Full name', h('input', { type: 'text', value: me.name, required: true })), field('a-email', 'Email (optional)', h('input', { type: 'email', value: me.email || '' })), h('button', { class: 'btn', type: 'submit' }, 'Save details'));
  f.addEventListener('submit', async ev => { ev.preventDefault(); clearMsgs(); try { const email = $('#a-email').value.trim(); me = await api('/api/me', { method: 'PATCH', body: { full_name: $('#a-name').value, email: email || null, clear_email: !email } }); say('Details saved.'); } catch (e) { fail(e); } });
  const mk = check('a-mkt', 'Send me offers and news by email.', me.marketing_email_opt_in);
  mk.querySelector('input').addEventListener('change', async ev => { clearMsgs(); try { me = await api('/api/me/consents', { method: 'PUT', body: { marketing_email_opt_in: ev.target.checked } }); say(ev.target.checked ? 'You will receive offers by email.' : 'You will not receive offers by email.'); } catch (e) { ev.target.checked = !ev.target.checked; fail(e); } });
  const exp = btn('Download my data', async () => { clearMsgs(); try { const res = await api('/api/me/data', { raw: true }); const url = URL.createObjectURL(await res.blob()); const a = h('a', { href: url, download: 'quickdrop-my-data.json' }); document.body.append(a); a.click(); a.remove(); URL.revokeObjectURL(url); say('Your data file has been downloaded.'); } catch (e) { fail(e); } }, 'secondary');
  const delSlot = h('div', { 'aria-live': 'polite' });
  const del = btn('Delete my account', () => {
    const pw = h('input', { type: 'password', autocomplete: 'current-password' });
    delSlot.replaceChildren(h('div', { class: 'card' }, h('p', {}, 'This removes your name, phone number, email and the details you wrote in errands and bookings. It cannot be undone. Payment records are kept without your name or phone number.'),
      field('del-pw', 'Enter your password to confirm', pw),
      h('div', { class: 'row' },
        btn('Yes, delete my account', async () => { clearMsgs(); try { const r = await api('/api/me/delete', { method: 'POST', body: { password: pw.value } }); sessionStorage.removeItem('qd_session'); me = null; renderNav(); goto('#/', r.message); } catch (e) { fail(e); } }, 'danger'),
        btn('Keep my account', () => { delSlot.replaceChildren(); del.focus(); }, 'secondary'))));
    pw.focus();
  }, 'secondary');
  main.replaceChildren(h('h1', {}, 'Account'), h('p', {}, `Signed in as ${me.display_name} (${me.role}). Phone ${me.phone}.`), h('h2', {}, 'Your details'), f,
    h('h2', {}, 'Emails'), h('fieldset', {}, h('legend', {}, 'Offers'), mk, h('p', { class: 'hint' }, 'Receipts and security notices are not offers and are sent either way, if you gave an email address.')),
    h('h2', {}, 'Your data'), h('p', {}, 'Get a copy of everything we hold about you.'), exp,
    h('h2', {}, 'Delete your account'), del, delSlot);
}, ['customer', 'runner', 'attendant', 'admin']);

// ---------- notifications ----------
async function refreshUnread() {
  if (!me) { unread = 0; return; }
  try { const r = await api('/api/notifications/unread-count'); if (r.unread !== unread) { unread = r.unread; renderNav(); } } catch { /* ignore */ }
}
def('/notifications', async () => {
  const data = await api('/api/notifications');
  const list = h('ul', { class: 'plain' }, data.items.length ? data.items.map(n => h('li', { class: 'card spaced' },
    h('h2', {}, n.read ? null : h('span', { class: 'badge' }, 'New'), n.read ? '' : ' ', n.title),
    h('p', {}, n.body), h('p', { class: 'hint' }, new Date(n.at).toLocaleString('en-KE')),
    n.link ? h('a', { href: n.link }, 'Open') : null)) : [h('li', {}, 'You have no notifications.')]);
  main.replaceChildren(h('h1', {}, 'Notifications'),
    data.unread ? btn('Mark all as read', async () => { await api('/api/notifications/read', { method: 'POST', body: {} }); unread = 0; renderNav(); route(); }, 'secondary') : null, list);
  if (data.unread) { await api('/api/notifications/read', { method: 'POST', body: {} }); unread = 0; renderNav(); }
}, ['customer', 'runner', 'attendant', 'admin']);

// ---------- legal ----------
def('legal', async doc => {
  const d = await api(`/api/legal/${encodeURIComponent(doc || '')}`);
  const box = h('div', { class: 'legal' });
  if (d.draft) box.append(h('p', { class: 'draft-note' }, 'Draft: this text is awaiting legal review and may still contain placeholders. Do not rely on it until it has been approved.'));
  const content = h('div', {}); content.innerHTML = d.html; // our own server-rendered text; business details are HTML-escaped on the server
  box.append(content); main.replaceChildren(box);
});

// ---------- business footer ----------
async function renderBusiness() {
  const b = await api('/api/business');
  $('#business').replaceChildren(h('strong', {}, b.legal_name), h('br'), `Company no. ${b.registration_number}`, h('br'), `KRA PIN ${b.tax_pin}`, h('br'), b.physical_address, h('br'),
    `Email ${b.contact_email}`, h('br'), `Phone ${b.contact_phone}`, h('br'), `Business permit ${b.business_permit}`, h('br'), `ODPC registration ${b.odpc_registration}`);
}

// ---------- cookie banner ----------
const CHOICE_KEY = 'qd_cookie_choice', YEAR = 365 * 24 * 3600 * 1000;
function readChoice() { try { const c = JSON.parse(localStorage.getItem(CHOICE_KEY)); return c && Date.now() - c.at < YEAR ? c : null; } catch { return null; } }
function saveChoice(analytics) { try { localStorage.setItem(CHOICE_KEY, JSON.stringify({ analytics, at: Date.now() })); } catch { /* storage blocked: ask again next time */ } applyConsent(analytics); }
function applyConsent(analytics) { /* Hook for optional analytics. Nothing is loaded today, so nothing happens even if analytics is true. */ document.documentElement.dataset.analytics = analytics ? 'on' : 'off'; }
function showBanner(openSettings = false) {
  const el = $('#cookie-banner'), cur = readChoice();
  const analytics = h('input', { type: 'checkbox', id: 'ck-an', ...(cur && cur.analytics ? { checked: true } : {}) });
  const settings = h('fieldset', { hidden: !openSettings }, h('legend', {}, 'Choose what we may store'),
    h('div', { class: 'check' }, h('input', { type: 'checkbox', id: 'ck-nec', checked: true, disabled: true }), h('label', { for: 'ck-nec' }, 'Strictly necessary: keeps you logged in and remembers this choice. Always on.')),
    h('div', { class: 'check' }, analytics, h('label', { for: 'ck-an' }, 'Optional analytics. Off unless you tick it. None is in use today.')),
    btn('Save choices', () => { saveChoice(analytics.checked); el.hidden = true; $('#main').focus(); }));
  el.replaceChildren(h('div', { class: 'inner' },
    h('p', {}, h('strong', {}, 'Cookies and similar storage. '), 'QuickDrop stores only what is needed to run the service. We do not use advertising or tracking cookies. ', h('a', { href: '#/legal/cookies' }, 'Read the Cookie Policy'), '.'),
    h('div', { class: 'row' },
      btn('Accept all', () => { saveChoice(true); el.hidden = true; $('#main').focus(); }),
      btn('Reject optional', () => { saveChoice(false); el.hidden = true; $('#main').focus(); }),
      btn('Settings', ev => { settings.hidden = !settings.hidden; ev.target.setAttribute('aria-expanded', String(!settings.hidden)); }, '', { 'aria-expanded': String(openSettings) })),
    settings));
  el.hidden = false;
}

// ---------- start ----------
(async function init() {
  try { tariff = await api('/api/tariff'); } catch (e) { fail(e); }
  await loadMe();
  const c = readChoice(); applyConsent(!!(c && c.analytics)); if (!c) showBanner();
  $('#cookie-settings').addEventListener('click', () => { showBanner(true); $('#cookie-banner').scrollIntoView(); const f = $('#cookie-banner button'); if (f) f.focus(); });
  renderBusiness().catch(() => {});
  refreshUnread();
  setInterval(refreshUnread, 30000);
  window.addEventListener('hashchange', route);
  route();
})();
