import { Viewer } from './viewer.js';

const $ = id => document.getElementById(id);
const token = new URLSearchParams(location.hash.slice(1)).get('t') || '';
const ROMAN = ['', 'I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X', 'XI'];
const PART = { Chassis: 'Châssis', Hull: 'Caisse', Turret: 'Tourelle', Gun: 'Canon' };
const partName = p => PART[p] || p.replace(/^Track/, 'Maillon de chenille ');

/** Crée un élément ; le texte passe toujours par textContent. */
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'class') e.className = v;
    else if (v === true) e.setAttribute(k, '');
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  e.append(...kids.filter(k => k != null));
  return e;
}

async function request(url, opt = {}) {
  const r = await fetch(url, { ...opt, headers: { 'X-Token': token } });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `Erreur ${r.status}`);
  return r;
}
const api = async (name, args = {}) => (await request(`/api/${name}`, { method: 'POST', body: JSON.stringify(args) })).json();

let toastTimer;
function toast(msg, good) {
  clearTimeout(toastTimer);
  $('toast').textContent = msg;
  $('toast').className = good ? 'good' : '';
  $('toast').hidden = false;
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, good ? 3500 : 12000);
}
$('toast').onclick = () => { $('toast').hidden = true; };
const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message); } };

/** Lance une tâche longue et attend sa fin. */
async function job(name, args) {
  $('busy-msg').textContent = 'Démarrage';
  $('busy-bar').value = 0;
  $('busy').hidden = false;
  try {
    await api(name, args);
    for (;;) {
      const j = await api('job');
      $('busy-msg').textContent = j.message;
      $('busy-bar').value = j.progress;
      if (!j.running) {
        if (j.error) throw new Error(j.error);
        return j.result;
      }
      await new Promise(r => setTimeout(r, 200));
    }
  } finally { $('busy').hidden = true; }
}

let state, tanks = [], tank = null, sel = {}, tiers = new Set(), viewer, effects = null, project = null, loadSeq = 0;
let mode = 'export', source = '', modded = {}, where = 'res_mods'; // source : mod affiché, vide pour les fichiers du jeu

// ---------------------------------------------------------------- onglets
function tab(name) {
  for (const b of document.querySelectorAll('nav button')) b.setAttribute('aria-selected', b.dataset.tab === name);
  for (const m of document.querySelectorAll('main')) m.hidden = m.id !== `tab-${name === 'modded' ? 'export' : name}`;
  if (name === 'export' || name === 'modded') setMode(name);
  if (name === 'back') guard(loadProjects)();
  if (name === 'mods') guard(loadInstalls)();
  const guide = document.querySelector('#tab-help iframe');
  if (name === 'help' && !guide.src) guide.src = guide.dataset.src;
}

/** Les onglets « WoT » et « Mods » partagent le viewer : seule la liste de gauche change. */
function setMode(name) {
  $('game-list').hidden = name !== 'export';
  $('modded-list').hidden = name !== 'modded';
  if (name !== mode) {
    mode = name;
    clearView();
  }
  $('l-split').hidden = name !== 'modded';
  if (name === 'modded' && !modded[where] && state.game) guard(loadModded)();
}
function clearView() {
  loadSeq++;
  tank = null;
  source = '';
  viewer?.clear();
  viewer?.draw();
  $('config').hidden = $('pick').hidden = true;
  $('view-title').replaceChildren();
  $('view-empty').textContent = mode === 'modded' ? 'Choisis un char modifié dans la liste' : 'Choisis un char dans la liste';
  for (const b of document.querySelectorAll('.tank')) b.setAttribute('aria-selected', 'false');
}
document.querySelectorAll('nav button').forEach(b => { b.onclick = () => tab(b.dataset.tab); });

// ---------------------------------------------------------------- liste des chars
function renderList() {
  const q = $('q').value.trim().toLowerCase(), na = $('f-nation').value, cl = $('f-class').value, sp = $('f-special').checked;
  const list = tanks.filter(t => (!q || `${t.name} ${t.short} ${t.tag}`.toLowerCase().includes(q)) && (!na || t.nation === na) &&
    (!cl || t.class === cl) && (!tiers.size || tiers.has(t.tier)) && (sp || !t.special));
  const groups = new Map();
  for (const t of list) (groups.get(t.nation) || groups.set(t.nation, []).get(t.nation)).push(t);
  const order = Object.keys(state.nations);
  const box = $('tanks');
  box.replaceChildren();
  for (const n of [...groups.keys()].sort((a, b) => order.indexOf(a) - order.indexOf(b))) {
    box.append(el('h3', {}, groups.get(n)[0].nationName));
    for (const t of groups.get(n)) {
      box.append(el('button', { class: 'tank', role: 'option', 'data-id': t.id, 'aria-selected': String(t.id === tank?.id), title: t.tag, onclick: guard(() => selectTank(t.id)) },
        el('span', { class: 't' }, ROMAN[t.tier] || t.tier), el('span', {}, t.name), el('span', { class: 'c' }, state.classes[t.class] || '')));
    }
  }
  if (!list.length) box.append(el('p', { class: 'foot muted' }, 'Aucun char ne correspond. Élargis les filtres.'));
  $('count').textContent = `${list.length} chars`;
}
['q', 'f-nation', 'f-class', 'f-special'].forEach(i => $(i).addEventListener('input', renderList));

const fill = (s, items, value) => { s.replaceChildren(...items.map(([v, t]) => el('option', { value: v }, t))); if (value != null) s.value = value; };
const skinName = s => s === 'default' ? 'Char de base' : s.replace(`${tank?.tag}_`, '').replace(/_/g, ' ');

/** `mod` : ligne de la liste des chars modifiés, absente pour un char du jeu. */
async function selectTank(id, mod, from = '') {
  const t = await api('tank', { id, source: from });
  tank = t;
  source = from;
  for (const b of document.querySelectorAll('.tank')) b.setAttribute('aria-selected', mod ? b.entry === mod : b.dataset.id === id);
  fill($('s-skin'), ['default', ...tank.skins].map(s => [s, skinName(s)]), mod?.skin || 'default');
  fill($('s-state'), Object.entries(state.states), mod?.state || 'undamaged');
  fill($('s-turret'), tank.turrets.map(t => [t.tag, t.name]), mod?.turret || tank.turrets.at(-1).tag);
  fill($('s-chassis'), tank.chassis.map(t => [t.tag, t.name]), mod?.chassis || tank.chassis.at(-1).tag);
  fillGuns();
  if (mod?.gun) $('s-gun').value = mod.gun;
  $('o-seg').checked = !!mod?.segments;
  $('config').hidden = false;
  $('export-out').replaceChildren();
  await show(false);
}
function fillGuns() {
  const guns = tank.turrets.find(t => t.tag === $('s-turret').value)?.guns || [];
  fill($('s-gun'), guns.map(g => [g.tag, g.name]), guns.at(-1)?.tag);
}

async function show(keep) {
  const mine = ++loadSeq;
  sel = { tank_id: tank.id, skin: $('s-skin').value, state: $('s-state').value, turret: $('s-turret').value, gun: $('s-gun').value, chassis: $('s-chassis').value, source };
  $('view-empty').textContent = 'Chargement du modèle';
  const buf = await (await request('/api/scene', { method: 'POST', body: JSON.stringify(sel) })).arrayBuffer();
  if (mine !== loadSeq) return;
  $('pick').hidden = true;
  const head = viewer.load(buf, keep);
  $('view-empty').textContent = head.parts.length ? '' : "Ce modèle n'est pas présent dans les fichiers de ton jeu.";
  $('view-title').replaceChildren(tank.name, el('small', {}, `Tier ${ROMAN[tank.tier]}, ${tank.nationName}${sel.skin === 'default' ? '' : ', ' + skinName(sel.skin)}${source ? ', version modifiée' : ''}`));
  $('parts').replaceChildren(...head.parts.map(p => el('label', { class: 'part', title: p.model },
    el('input', { type: 'checkbox', checked: true, onchange: e => viewer.show(p.part, e.target.checked) }),
    partName(p.part) + (p.fallback ? ' (char de base)' : ''),
    el('small', {}, `${p.meshes.reduce((a, m) => a + m.tris, 0).toLocaleString('fr')} tri.`))));
  if (head.errors.length) toast(head.errors.join('\n'));
}
['s-skin', 's-state', 's-gun', 's-chassis'].forEach(i => { $(i).onchange = guard(() => show(true)); });
$('s-turret').onchange = guard(() => { fillGuns(); return show(true); });
document.querySelectorAll('[data-view]').forEach(b => {
  b.onclick = () => b.dataset.view === 'reset' ? viewer.reset() : b.setAttribute('aria-pressed', viewer.toggle(b.dataset.view));
});

function picked(h) {
  $('pick').hidden = !h;
  if (!h) return;
  const rows = [['Matériau', h.mat.identifier], ['Shader', h.mat.fx], ...Object.entries(h.mat.textures).map(([k, v]) => [k, v])];
  $('pick').replaceChildren(el('strong', {}, `${partName(h.part)}, ${h.name}`), el('dl', {}, ...rows.flatMap(([k, v]) => [el('dt', {}, k), el('dd', {}, v)])));
}

// ---------------------------------------------------------------- chars modifiés
async function loadModded() {
  modded[where] = await job('modded', { where });
  renderModded();
}
function renderModded() {
  const list = modded[where] || [];
  const box = $('modded');
  box.replaceChildren();
  for (const s of list) {
    box.append(el('h3', { title: s.path }, s.name, s.added ? el('button', { title: 'Retirer de la liste, sans supprimer les fichiers', onclick: guard(async () => { await api('mod_source', { path: s.path, remove: true }); await loadModded(); }) }, 'Retirer') : null));
    const line = e => {
      const style = e.skin === 'default' ? 'Char de base' : e.skin.replace(`${e.tank.tag}_`, '').replace(/_/g, ' ');
      const b = el('button', { class: 'tank', role: 'option', 'aria-selected': 'false', title: `${e.tank.tag} : ${e.parts.map(partName).join(', ')}`, onclick: guard(() => selectTank(e.tank.id, e, s.path)) },
        el('span', { class: 't' }, ROMAN[e.tank.tier] || e.tank.tier), el('span', {}, e.tank.name, el('small', {}, style)), el('span', { class: 'c' }, [e.kind === 'model' ? '' : 'Textures', e.state === 'destroyed' ? 'Épave' : ''].filter(Boolean).join(', ')));
      b.entry = e;
      return b;
    };
    box.append(...s.tanks.filter(e => e.kind === 'model').map(line), ...s.tanks.filter(e => e.kind !== 'model').map(line));
    if (s.error) box.append(el('p', { class: 'muted' }, s.error));
    else if (s.unknown.length) box.append(el('p', { class: 'muted' }, `Chars absents de cette version du jeu : ${s.unknown.join(', ')}`));
    else if (!s.tanks.length) box.append(el('p', { class: 'muted' }, 'Aucun char modifié ici.'));
  }
  if (!list.length) box.append(el('p', { class: 'muted' }, where === 'added' ? 'Ajoute un dossier ou un .wotmod rangé ailleurs sur ton PC.' : `Aucun char modifié dans le dossier ${where} du jeu.`));
  clearView();
}
const showWhere = guard(async w => {
  where = w;
  for (const b of document.querySelectorAll('[data-where]')) b.setAttribute('aria-pressed', b.dataset.where === w);
  if (modded[w]) renderModded(); else await loadModded();
});
document.querySelectorAll('[data-where]').forEach(b => { b.onclick = () => showWhere(b.dataset.where); });
const addSource = kind => guard(async () => {
  const { path } = await api('pick', { kind });
  if (!path) return;
  await api('mod_source', { path });
  delete modded.added;
  await showWhere('added');
});
$('m-folder').onclick = addSource('folder');
$('m-file').onclick = addSource('mod');
$('m-refresh').onclick = guard(loadModded);

// ---------------------------------------------------------------- export
const notes = (w = [], f = []) => el('ul', { class: 'notes' }, ...f.map(x => el('li', { class: 'f' }, el('b', {}, 'Corrigé'), el('span', {}, x))), ...w.map(x => el('li', { class: 'w' }, el('b', {}, 'À vérifier'), el('span', {}, x))));

$('go-export').onclick = guard(async () => {
  const formats = [...document.querySelectorAll('[data-fmt]:checked')].map(c => c.dataset.fmt);
  const r = await job('export', { ...sel, formats, hd: $('o-hd').checked, segments: $('o-seg').checked, split: $('o-split').checked });
  const out = $('export-out');
  out.replaceChildren(el('p', { class: 'ok' }, 'Export terminé' + (r.pieces ? `, ${r.pieces} pièces séparées` : '')), el('p', { class: 'muted' }, r.folder));
  const act = el('div', { class: 'actions' });
  if (r.files.blend) act.append(el('button', { class: 'primary', onclick: guard(() => api('reveal', { path: r.files.blend, open: true })) }, 'Ouvrir dans Blender'));
  act.append(el('button', { onclick: guard(() => api('reveal', { path: r.folder })) }, 'Ouvrir le dossier'));
  out.append(act, notes(r.warnings));
  act.scrollIntoView({ block: 'nearest' });
});

// ---------------------------------------------------------------- retour
async function loadProjects() {
  const list = state.game ? await api('projects') : [];
  $('projects').replaceChildren(...list.map(p => el('button', { class: 'project', 'aria-pressed': String(p.folder === project?.folder), onclick: guard(() => openProject(p)) },
    el('span', {}, p.label), el('small', {}, `${p.tank.name}, tier ${ROMAN[p.tank.tier]}, enregistré le ${new Date(p.mtime * 1000).toLocaleString('fr', { dateStyle: 'short', timeStyle: 'short' })}`))));
  if (!list.length) $('projects').append(el('p', { class: 'muted' }, "Aucun projet pour l'instant. Exporte d'abord un char depuis « WoT vers Blender »."));
  return list;
}

async function openProject(p, file) {
  project = p;
  effects ||= await api('effects');
  const d = await api('tank', { id: p.tank.id });
  const tu = d.turrets.find(t => t.tag === p.selection.turret) || d.turrets.at(-1);
  const gun = tu.guns.find(g => g.tag === p.selection.gun) || tu.guns.at(-1);
  $('back-title').textContent = p.label;
  fill($('b-file'), p.files.map(f => [f.path, f.name]), file || p.files[0]?.path);
  const nm = s => s === 'default' ? 'Le char de base' : `Le style ${s.replace(`${d.tag}_`, '').replace(/_/g, ' ')}`;
  fill($('b-skin'), ['default', ...d.skins].map(s => [s, nm(s)]), p.selection.skin);
  $('b-parts').replaceChildren(...p.parts.map(x => el('label', { class: 'check' }, el('input', { type: 'checkbox', checked: true, value: x }), partName(x))));
  fill($('b-gunfx'), [['', `Inchangé${p.effects.gunEffect || gun?.effects ? ` (${p.effects.gunEffect || gun.effects})` : ''}`], ...effects.guns.map(x => [x, x])], '');
  fill($('b-exhaust'), [['', `Inchangé${p.effects.exhaust || d.hull.exhaust ? ` (${p.effects.exhaust || d.hull.exhaust})` : ''}`], ...effects.exhaust.map(x => [x, x === 'null' ? 'Aucune fumée' : x])], '');
  $('convert-out').replaceChildren();
  $('back-opts').hidden = false;
  for (const b of document.querySelectorAll('.project')) b.setAttribute('aria-pressed', b.firstChild.textContent === p.label);
}

$('pick-file').onclick = guard(async () => {
  const { path } = await api('pick', { kind: 'model' });
  if (!path) return;
  const low = path.toLowerCase();
  const p = (await loadProjects()).find(x => low.startsWith(x.folder.toLowerCase() + '\\'));
  if (!p) throw new Error("Ce fichier n'est pas dans un dossier de projet. Place-le à côté du project.json créé par l'export.");
  if (!p.files.some(f => f.path.toLowerCase() === low)) p.files.unshift({ path, name: path.split('\\').pop() });
  await openProject(p, p.files.find(f => f.path.toLowerCase() === low).path);
});

const size = n => n > 1048576 ? `${(n / 1048576).toFixed(1).replace('.', ',')} Mo` : `${Math.max(1, Math.round(n / 1024))} Ko`;
$('go-convert').onclick = guard(async () => {
  const parts = [...document.querySelectorAll('#b-parts input:checked')].map(i => i.value);
  if (!parts.length) throw new Error('Choisis au moins une pièce à remplacer.');
  if (!$('b-file').value) throw new Error('Ce projet ne contient aucun fichier .blend, .fbx ou .glb.');
  $('convert-out').replaceChildren();
  const r = await job('convert', { file: $('b-file').value, target_skin: $('b-skin').value, parts, keep_lods: $('b-lods').checked, gunEffect: $('b-gunfx').value, exhaust: $('b-exhaust').value });
  const readable = f => /\.(xml|model|visual_processed)$/.test(f);
  const done = el('div');
  const act = el('div', { class: 'actions' },
    el('button', { class: 'primary', onclick: guard(async () => {
      const i = await api('install');
      done.replaceChildren(el('p', { class: 'ok' }, 'Mod installé. Redémarre le jeu pour le voir.'), el('p', { class: 'muted' }, i.root + (i.backups ? `. ${i.backups} fichiers existants sauvegardés.` : '')));
    }) }, 'Installer dans le jeu'),
    el('button', { onclick: guard(async () => {
      const w = await api('wotmod');
      done.replaceChildren(el('p', { class: 'ok' }, 'Archive créée'), el('p', { class: 'muted' }, w.path), el('button', { onclick: guard(() => api('reveal', { path: w.path })) }, 'Ouvrir le dossier'));
    }) }, 'Créer un .wotmod à partager'));
  $('convert-out').replaceChildren(el('p', { class: 'ok' }, 'Conversion réussie, fichiers vérifiés'), notes(r.warnings, r.fixes), act, done,
    el('h2', {}, `${r.files.length} fichiers générés`),
    el('table', { class: 'files' }, ...r.files.map(f => el('tr', {}, el('td', {}, readable(f.path) ? el('button', { class: 'link', title: 'Afficher le XML', onclick: guard(() => preview(f.path)) }, f.path) : f.path), el('td', { class: 'muted' }, size(f.size))))));
});
async function preview(path) {
  $('dlg-text').textContent = (await api('preview', { path })).text;
  $('dlg-title').textContent = path;
  $('dlg').showModal();
}
$('dlg-close').onclick = () => $('dlg').close();

// ---------------------------------------------------------------- mods installés
async function loadInstalls() {
  const list = await api('installs');
  $('installs').replaceChildren(...list.map(i => el('div', { class: 'mod' },
    el('div', {}, el('strong', {}, i.name), el('br'), el('span', { class: 'muted' }, `${i.count} fichiers, ${i.date}, ${i.root}`)),
    el('button', { onclick: guard(async () => {
      const r = await api('uninstall', { id: i.id });
      await loadInstalls();
      toast(`${r.removed} fichiers retirés.${r.kept.length ? ` ${r.kept.length} conservés car modifiés depuis.` : ''}`, true);
    }) }, 'Désinstaller'))));
  if (!list.length) $('installs').append(el('p', {}, 'Aucun mod installé avec cette application.'));
}

// ---------------------------------------------------------------- réglages
function renderState() {
  $('status').textContent = state.game ? `${state.realm} ${state.gameVersion}${state.blender ? '' : ', Blender introuvable'}` : 'Aucun jeu ouvert';
  $('c-game').value = state.game || state.suggested;
  $('c-blender').value = state.blender || '';
  $('c-ws').value = state.workspace;
  $('c-info').textContent = state.resMods ? `Les mods seront installés dans ${state.resMods}` : '';
}
document.querySelectorAll('[data-pick]').forEach(b => {
  b.onclick = guard(async () => { const { path } = await api('pick', { kind: b.dataset.pick }); if (!path) return; $(b.dataset.for).value = path; if (b.dataset.for !== 'c-game') await saveSettings(); });
});
async function saveSettings() {
  const r = await api('settings', { blender: $('c-blender').value, workspace: $('c-ws').value });
  state = r;
  renderState();
  toast('Réglages enregistrés.', true);
  if (r.oldWorkspace === r.workspace) return;
  project = null;
  $('back-opts').hidden = true;
  $('c-copy').replaceChildren();
  if (!r.oldProjects) return;
  const n = r.oldProjects > 1 ? `${r.oldProjects} projets sont restés` : '1 projet est resté';
  $('c-copy').append(el('p', {}, `${n} dans ${r.oldWorkspace}. La copie les rend visibles ici, sans toucher aux originaux.`),
    el('button', { onclick: guard(async () => {
      const c = await job('copy_projects', { from: r.oldWorkspace });
      $('c-copy').replaceChildren(el('p', { class: 'ok' }, `Projets copiés : ${c.copied}.${c.kept.length ? ` Déjà présents, non remplacés : ${c.kept.join(', ')}.` : ''}`));
    }) }, 'Copier dans le nouveau dossier'));
}
$('c-save').onclick = guard(saveSettings);
async function openGame(path) {
  state = await job('open', { path });
  effects = project = null;
  modded = {};
  $('back-opts').hidden = true;
  tanks = await api('tanks');
  const present = new Set(tanks.map(t => t.nation));
  fill($('f-nation'), [['', 'Toutes les nations'], ...Object.entries(state.nations).filter(([k]) => present.has(k)), ...[...present].filter(n => !state.nations[n]).map(n => [n, n])], '');
  renderState();
  renderList();
  tab('export');
  clearView();
}
$('c-open').onclick = guard(() => openGame($('c-game').value));

// ---------------------------------------------------------------- démarrage
guard(async () => {
  state = await api('state');
  fill($('f-class'), [['', 'Tous les types'], ...Object.entries(state.classes)]);
  $('tiers').append(...ROMAN.slice(1).map((r, i) => el('button', { 'aria-pressed': 'false', onclick: e => {
    const t = i + 1;
    tiers.has(t) ? tiers.delete(t) : tiers.add(t);
    e.currentTarget.setAttribute('aria-pressed', tiers.has(t));
    renderList();
  } }, r)));
  renderState();
  viewer = new Viewer($('canvas'), async p => (await request(`/texture?p=${encodeURIComponent(p)}&s=${encodeURIComponent(source)}`)).arrayBuffer(), picked);
  window.viewer = viewer;
  if (!state.suggested) { tab('settings'); return; }
  try { await openGame(state.suggested); } catch (e) { tab('settings'); throw e; }
})();
