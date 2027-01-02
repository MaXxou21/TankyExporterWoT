import { Viewer } from './viewer.js';
import { flag } from './flags.js';
import { LIGHTS, backdrop } from './lights.js';
import { UVMap } from './uvmap.js';
import { THEMES, DEFAULT, applyTheme, readable } from './theme.js';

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

let state, tanks = [], tank = null, sel = {}, viewer, effects = null, project = null, loadSeq = 0;
let mode = 'export', source = '', modded = {}, where = 'res_mods', skins = null, onlySkins = false; // source : mod affiché, vide pour les fichiers du jeu

// ---------------------------------------------------------------- onglets
const VIEWS = ['export', 'modded', 'back'];
function tab(name) {
  for (const b of document.querySelectorAll('nav button')) b.setAttribute('aria-selected', b.dataset.tab === name);
  for (const m of document.querySelectorAll('main')) m.hidden = m.id !== `tab-${VIEWS.includes(name) ? 'export' : name}`;
  if (VIEWS.includes(name)) setMode(name);
  if (name === 'back') guard(async () => { await loadProjects(); if (project && !source) await look(); })();
  if (name === 'mods') guard(loadInstalls)();
  const guide = document.querySelector('#tab-help iframe');
  if (name === 'help' && !guide.src) guide.src = guide.dataset.src;
}

/** Ces trois onglets partagent le viewer : seuls la liste de gauche et le panneau de droite changent. */
function setMode(name) {
  $('game-list').hidden = name !== 'export';
  $('modded-list').hidden = name !== 'modded';
  $('back-list').hidden = name !== 'back';
  if (name !== mode) {
    mode = name;
    openUV(false);
    openShot(false);
    useFilters();
    clearView();
  }
  $('t-shot').hidden = name !== 'back';
  $('t-uv').hidden = name === 'back';
  if (name === 'modded' && !modded[where] && state.game) guard(loadModded)();
}
function clearView() {
  loadSeq++;
  tank = null;
  entry = null;
  source = '';
  viewer?.clear();
  viewer?.draw();
  uvReset();
  $('config').hidden = $('pick').hidden = true;
  $('back-opts').hidden = mode !== 'back' || !project || !!shot;
  $('grip').hidden = !uvOn && (mode !== 'back' || !project);
  $('view-title').replaceChildren();
  $('view-empty').textContent = { modded: 'Choisis un char modifié dans la liste', back: 'Enregistre ton travail dans Blender (Ctrl+S), puis choisis le projet dans la liste' }[mode] || 'Choisis un char dans la liste';
  for (const b of document.querySelectorAll('.tank')) b.setAttribute('aria-selected', 'false');
}
document.querySelectorAll('nav button').forEach(b => { b.onclick = () => tab(b.dataset.tab); });

// ---------------------------------------------------------------- liste des chars
/** Chaque liste garde sa recherche ; les champs à l'écran sont les mêmes et changent de place. */
const blank = () => ({ q: '', nation: '', cl: '', tiers: new Set() });
let filters = { export: blank(), modded: blank() }, F = filters.export, entry = null;
const match = t => (!F.q || `${t.name} ${t.short} ${t.tag}`.toLowerCase().includes(F.q.trim().toLowerCase())) && (!F.nation || t.nation === F.nation) &&
  (!F.cl || t.class === F.cl) && (!F.tiers.size || F.tiers.has(t.tier));
function useFilters() {
  if (!filters[mode]) return;
  F = filters[mode];
  $(mode === 'export' ? 'game-filters' : 'modded-filters').append($('common-filters'));
  $('q').value = F.q;
  $('f-class').value = F.cl;
  [...$('tiers').children].forEach((b, i) => b.setAttribute('aria-pressed', F.tiers.has(i + 1)));
  setNation(F.nation);
}
const refresh = () => mode === 'modded' ? renderModded() : renderList();

function renderList() {
  const sp = $('f-special').checked;
  const list = tanks.filter(t => match(t) && (sp || !t.special) && (!onlySkins || skins?.[t.id]));
  const groups = new Map();
  for (const t of list) (groups.get(t.nation) || groups.set(t.nation, []).get(t.nation)).push(t);
  const order = Object.keys(state.nations);
  const box = $('tanks');
  box.replaceChildren();
  for (const n of [...groups.keys()].sort((a, b) => order.indexOf(a) - order.indexOf(b))) {
    box.append(el('h3', {}, flag(n), groups.get(n)[0].nationName));
    for (const t of groups.get(n)) {
      box.append(el('button', { class: 'tank', role: 'option', 'data-id': t.id, 'aria-selected': String(t.id === tank?.id), title: t.tag, onclick: guard(() => selectTank(t.id)) },
        el('span', { class: 't' }, ROMAN[t.tier] || t.tier), el('span', { class: 's', title: skins?.[t.id] ? `${skins[t.id]} skin${skins[t.id] > 1 ? 's' : ''} 3D` : null }, skins?.[t.id] ? '🎨' : ''), el('span', { class: 'n' }, t.name), el('span', { class: 'c' }, state.classes[t.class] || '')));
    }
  }
  if (!list.length) box.append(el('p', { class: 'foot muted' }, onlySkins && !skins ? 'Recherche des skins 3D en cours…' : 'Aucun char ne correspond. Élargis les filtres.'));
  $('count').textContent = `${list.length} chars`;
}
$('q').addEventListener('input', () => { F.q = $('q').value; refresh(); });
$('f-class').addEventListener('input', () => { F.cl = $('f-class').value; refresh(); });
$('f-special').addEventListener('input', renderList);
$('f-skins').onclick = () => { onlySkins = !onlySkins; $('f-skins').setAttribute('aria-pressed', onlySkins); renderList(); };

/** Menu des nations : un <select> ne peut pas contenir d'image. */
function setNation(n) {
  F.nation = n;
  $('f-nation').replaceChildren(...[flag(n), n ? state.nations[n] || n : 'Toutes les nations'].filter(Boolean));
  for (const b of $('nations').children) b.setAttribute('aria-selected', b.dataset.n === n);
  openNations(false);
  refresh();
}
function openNations(on) {
  $('nations').hidden = !on;
  $('f-nation').setAttribute('aria-expanded', on);
  if (on) ($('nations').querySelector('[aria-selected=true]') || $('nations').firstChild)?.focus();
}
$('f-nation').onclick = () => openNations($('nations').hidden);
$('nations').onkeydown = e => {
  const all = [...$('nations').children], i = all.indexOf(document.activeElement);
  const to = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: all.length - 1 }[e.key];
  if (to != null) { e.preventDefault(); all[(to + all.length) % all.length].focus(); }
  if (e.key === 'Escape') { openNations(false); $('f-nation').focus(); }
};
document.addEventListener('pointerdown', e => { if (!e.target.closest('.menu')) openNations(false); });

const fill = (s, items, value) => { s.replaceChildren(...items.map(([v, t]) => el('option', { value: v }, t))); if (value != null) s.value = value; };
const skinName = s => s === 'default' ? 'Char de base' : s.replace(`${tank?.tag}_`, '').replace(/_/g, ' ');

/** `mod` : ligne de la liste des chars modifiés, absente pour un char du jeu. */
async function selectTank(id, mod, from = '') {
  const t = await api('tank', { id, source: from });
  tank = t;
  entry = mod || null;
  source = from;
  for (const b of document.querySelectorAll('.tank')) b.setAttribute('aria-selected', mod ? b.entry === mod : b.dataset.id === id);
  fill($('s-skin'), ['default', ...tank.skins].map(s => [s, skinName(s)]), mod?.skin || 'default');
  fill($('s-state'), Object.entries(state.states), mod?.state || 'undamaged');
  fill($('s-turret'), tank.turrets.map(t => [t.tag, t.name]), mod?.turret || tank.turrets.at(-1).tag);
  fill($('s-chassis'), tank.chassis.map(t => [t.tag, t.name]), mod?.chassis || tank.chassis.at(-1).tag);
  fillGuns();
  if (mod?.gun) $('s-gun').value = mod.gun;
  $('o-seg').checked = !!mod?.segments;
  $('config').hidden = uvOn;
  $('grip').hidden = false;
  $('export-out').replaceChildren();
  await show(false);
}
function fillGuns() {
  const guns = tank.turrets.find(t => t.tag === $('s-turret').value)?.guns || [];
  fill($('s-gun'), guns.map(g => [g.tag, g.name]), guns.at(-1)?.tag);
}

/** Charge une scène dans le viewer. Renvoie son en-tête, ou null si une autre demande est passée devant. */
async function draw(args, keep) {
  const mine = ++loadSeq;
  $('view-empty').textContent = 'Chargement du modèle';
  const buf = await (await request('/api/scene', { method: 'POST', body: JSON.stringify(args) })).arrayBuffer();
  if (mine !== loadSeq) return null;
  $('pick').hidden = true;
  const head = viewer.load(buf, keep);
  uvReset();
  $('view-empty').textContent = head.parts.length ? '' : "Ce modèle n'est pas présent dans les fichiers de ton jeu.";
  if (head.errors.length) toast(head.errors.join('\n'));
  return head;
}

async function show(keep) {
  sel = { tank_id: tank.id, skin: $('s-skin').value, state: $('s-state').value, turret: $('s-turret').value, gun: $('s-gun').value, chassis: $('s-chassis').value, source };
  const head = await draw(sel, keep);
  if (!head) return;
  $('view-title').replaceChildren(tank.name, el('small', {}, `Tier ${ROMAN[tank.tier]}, ${tank.nationName}${sel.skin === 'default' ? '' : ', ' + skinName(sel.skin)}${source ? ', version modifiée' : ''}`));
  $('parts').replaceChildren(...head.parts.map(p => el('label', { class: 'part', title: p.model },
    el('input', { type: 'checkbox', checked: true, onchange: e => { viewer.show(p.part, e.target.checked); uvMark([]); } }),
    partName(p.part) + (p.fallback ? ' (char de base)' : ''),
    el('small', {}, `${p.meshes.reduce((a, m) => a + m.tris, 0).toLocaleString('fr')} tri.`))));
}
['s-skin', 's-state', 's-gun', 's-chassis'].forEach(i => { $(i).onchange = guard(() => show(true)); });
$('s-turret').onchange = guard(() => { fillGuns(); return show(true); });
document.querySelectorAll('[data-view]').forEach(b => {
  b.onclick = () => b.dataset.view === 'reset' ? viewer.reset() : b.setAttribute('aria-pressed', viewer.toggle(b.dataset.view));
});

function picked(h) {
  if (uvOn || shot) h = null; // ces outils occupent déjà cette place
  $('pick').hidden = !h;
  if (!h) return;
  const rows = [['Matériau', h.mat.identifier], ['Shader', h.mat.fx], ...Object.entries(h.mat.textures).map(([k, v]) => [k, v])];
  $('pick').replaceChildren(el('strong', {}, `${partName(h.part)}, ${h.name}`), el('dl', {}, ...rows.flatMap(([k, v]) => [el('dt', {}, k), el('dd', {}, v)])));
}

// ---------------------------------------------------------------- chars modifiés
async function loadModded() {
  modded[where] = await job('modded', { where });
  renderModded();
  clearView();
}
function renderModded() {
  const list = modded[where] || [], box = $('modded'), wrecks = $('f-wrecks').checked;
  const active = F.q || F.nation || F.cl || F.tiers.size;
  let shown = 0, hidden = 0;
  box.replaceChildren();
  for (const s of list) {
    const ok = s.tanks.filter(e => match(e.tank)), keep = ok.filter(e => wrecks || e.state !== 'destroyed');
    shown += keep.length;
    hidden += ok.length - keep.length;
    if (!keep.length && !s.added && (active || s.tanks.length)) continue;
    box.append(el('h3', { title: s.path }, s.name, s.added ? el('button', { title: 'Retirer de la liste, sans supprimer les fichiers', onclick: guard(async () => { await api('mod_source', { path: s.path, remove: true }); await loadModded(); }) }, 'Retirer') : null));
    const line = e => {
      const style = e.skin === 'default' ? 'Char de base' : e.skin.replace(`${e.tank.tag}_`, '').replace(/_/g, ' ');
      const b = el('button', { class: 'tank', role: 'option', 'aria-selected': String(e === entry), title: `${e.tank.tag} : ${e.parts.map(partName).join(', ')}`, onclick: guard(() => selectTank(e.tank.id, e, s.path)) },
        el('span', { class: 't' }, ROMAN[e.tank.tier] || e.tank.tier), el('span', { title: e.tank.nationName }, flag(e.tank.nation)), el('span', { class: 'n' }, e.tank.name, el('small', {}, style)), el('span', { class: 'c' }, [e.kind === 'model' ? '' : 'Textures', e.state === 'destroyed' ? 'Épave' : ''].filter(Boolean).join(', ')));
      b.entry = e;
      return b;
    };
    box.append(...keep.filter(e => e.kind === 'model').map(line), ...keep.filter(e => e.kind !== 'model').map(line));
    if (s.error) box.append(el('p', { class: 'muted' }, s.error));
    else if (s.unknown.length) box.append(el('p', { class: 'muted' }, `Chars absents de cette version du jeu : ${s.unknown.join(', ')}`));
    else if (!s.tanks.length && !list.some(x => x !== s && x.path.startsWith(s.path + '\\'))) box.append(el('p', { class: 'muted' }, s.archives ? `${s.archives} mods trouvés, mais aucun ne modifie un char.` : 'Aucun char modifié ici.'));
  }
  if (!list.length) box.append(el('p', { class: 'muted' }, where === 'added' ? 'Ajoute un dossier ou un .wotmod rangé ailleurs sur ton PC.' : `Aucun char modifié dans le dossier ${where} du jeu.`));
  else if (!shown && (hidden || active)) box.append(el('p', { class: 'muted' }, hidden ? 'Il ne reste que des épaves. Coche « Afficher les épaves » pour les voir.' : 'Aucun char ne correspond. Élargis les filtres.'));
  const s = n => n > 1 ? 's' : '';
  $('m-count').textContent = list.length ? `${shown} version${s(shown)} modifiée${s(shown)}${hidden ? `, ${hidden} épave${s(hidden)} masquée${s(hidden)}` : ''}` : '';
}
const showWhere = guard(async w => {
  where = w;
  for (const b of document.querySelectorAll('[data-where]')) b.setAttribute('aria-pressed', b.dataset.where === w);
  if (modded[w]) { renderModded(); clearView(); } else await loadModded();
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
$('f-wrecks').onchange = renderModded;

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
  $('projects').replaceChildren(...list.map(p => el('button', { class: 'project', 'aria-pressed': String(p.folder === project?.folder), title: p.folder, onclick: guard(() => openProject(p)) },
    el('span', {}, p.label), el('small', {}, `${p.tank.name}, ${new Date(p.mtime * 1000).toLocaleString('fr', { dateStyle: 'short', timeStyle: 'short' })}`))));
  if (!list.length) $('projects').append(el('p', { class: 'muted' }, "Aucun projet pour l'instant. Exporte d'abord un char depuis « WoT vers Blender »."));
  return list;
}

const backArgs = () => ({ file: $('b-file').value, target_skin: $('b-skin').value, parts: [...document.querySelectorAll('#b-parts input:checked')].map(i => i.value),
  keep_lods: $('b-lods').checked, gunEffect: $('b-gunfx').value, exhaust: $('b-exhaust').value });

/** Montre un résultat de conversion, exactement comme il sera dans le jeu. */
async function showResult(r, keep) {
  source = r.source;
  if (await draw({ ...r.sel, source: r.source }, keep)) $('view-title').replaceChildren(project.tank.name, el('small', {}, r.source === '@built' ? 'Résultat de la conversion' : 'Aperçu du fichier Blender'));
}
let lookSeq = 0;
async function look() {
  const mine = ++lookSeq;
  clearView();
  if (!$('b-file').value) { $('view-empty').textContent = 'Ce projet ne contient aucun fichier .blend, .fbx ou .glb.'; return; }
  $('view-title').replaceChildren(project.tank.name);
  $('view-empty').textContent = 'Blender lit ton fichier, quelques secondes…';
  $('convert-out').replaceChildren();
  try {
    const r = await api('look', backArgs());
    if (mine === lookSeq && mode === 'back') await showResult(r, false);
  } catch (e) {
    if (mine === lookSeq && mode === 'back') $('view-empty').textContent = `Aperçu impossible : ${e.message}`;
  }
}
$('b-look').onclick = look;
$('b-file').onchange = $('b-skin').onchange = look;
$('b-wgpdc').onchange = guard(() => { state.ui.wgpdc = $('b-wgpdc').checked; return api('ui', { wgpdc: state.ui.wgpdc }); });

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
  $('b-wgpdc').checked = state.ui.wgpdc;
  for (const b of document.querySelectorAll('.project')) b.setAttribute('aria-pressed', b.title === p.folder);
  await look();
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
  const args = backArgs();
  if (!args.parts.length) throw new Error('Choisis au moins une pièce à remplacer.');
  if (!$('b-file').value) throw new Error('Ce projet ne contient aucun fichier .blend, .fbx ou .glb.');
  $('convert-out').replaceChildren();
  lookSeq++;
  const r = await job('convert', args);
  const readable = f => /\.(xml|model|visual_processed)$/.test(f);
  const done = el('div');
  const act = el('div', { class: 'actions' },
    el('button', { class: 'primary', onclick: guard(async () => {
      const i = await api('install', { wgpdc: $('b-wgpdc').checked });
      const cache = { deleted: 'data.wgpdc supprimé.', locked: "data.wgpdc n'a pas pu être supprimé : ferme le jeu, puis installe de nouveau." }[i.wgpdc];
      done.replaceChildren(...[el('p', { class: 'ok' }, 'Mod installé. Redémarre le jeu pour le voir.'), el('p', { class: 'muted' }, i.folder + (i.backups ? `. ${i.backups} fichiers existants sauvegardés.` : '')),
        cache && el('p', { class: i.wgpdc === 'locked' ? 'warn' : 'muted' }, cache), el('button', { onclick: guard(() => api('reveal', { path: i.folder })) }, 'Ouvrir dans le dossier')].filter(Boolean));
      done.scrollIntoView({ block: 'nearest' });
    }) }, 'Installer dans le jeu'),
    el('button', { onclick: guard(async () => {
      const w = await api('wotmod');
      done.replaceChildren(el('p', { class: 'ok' }, 'Archive créée'), el('p', { class: 'muted' }, w.path), el('button', { onclick: guard(() => api('reveal', { path: w.path })) }, 'Ouvrir le dossier'));
    }) }, 'Créer un .wotmod à partager'));
  $('convert-out').replaceChildren(el('p', { class: 'ok' }, 'Conversion réussie, fichiers vérifiés'), notes(r.warnings, r.fixes), act, done,
    el('h2', {}, `${r.files.length} fichiers générés`),
    el('table', { class: 'files' }, ...r.files.map(f => el('tr', {}, el('td', {}, readable(f.path) ? el('button', { class: 'link', title: 'Afficher le XML', onclick: guard(() => preview(f.path)) }, f.path) : f.path), el('td', { class: 'muted' }, size(f.size))))));
  await showResult(r, true);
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
  $('ver').textContent = state.version;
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
  skins = null;
  tanks = await api('tanks');
  const present = new Set(tanks.map(t => t.nation));
  const list = [...Object.keys(state.nations).filter(k => present.has(k)), ...[...present].filter(n => !state.nations[n])];
  $('nations').replaceChildren(...['', ...list].map(n => el('button', { role: 'option', 'data-n': n, onclick: () => setNation(n) }, flag(n), n ? state.nations[n] || n : 'Toutes les nations')));
  renderState();
  filters = { export: blank(), modded: blank() };
  setMode('export');
  useFilters();
  const opened = state.game;
  api('skins').then(r => { if (state.game === opened) { skins = r; renderList(); } }).catch(() => {}); // la liste reste utilisable pendant ce temps
  tab('export');
  clearView();
}
$('c-open').onclick = guard(() => openGame($('c-game').value));

// ---------------------------------------------------------------- largeur du panneau
function panelWidth(w) {
  w = Math.round(Math.max(290, Math.min(w, $('tab-export').clientWidth - 560, 900)));
  $('tab-export').style.setProperty('--panel-w', `${w}px`);
  return w;
}
$('grip').onpointerdown = e => {
  e.preventDefault();
  $('grip').setPointerCapture(e.pointerId);
  $('grip').onpointermove = m => { state.ui.panel = panelWidth($('tab-export').getBoundingClientRect().right - m.clientX); };
  $('grip').onpointerup = $('grip').onpointercancel = () => {
    $('grip').onpointermove = $('grip').onpointerup = $('grip').onpointercancel = null;
    guard(() => api('ui', { panel: state.ui.panel }))();
  };
};
$('grip').onkeydown = e => {
  const d = { ArrowLeft: 20, ArrowRight: -20 }[e.key];
  if (d) { state.ui.panel = panelWidth(state.ui.panel + d); guard(() => api('ui', { panel: state.ui.panel }))(); }
};
addEventListener('resize', () => { if (state) panelWidth(state.ui.panel); });

// ---------------------------------------------------------------- lumière
let light, lightTimer;
function setLight(change, save = true) {
  light = { ...light, ...change };
  viewer.setLight(light);
  const [a, b] = backdrop(LIGHTS[light.preset]);
  document.querySelector('.view').style.cssText = `--sky1:${a};--sky2:${b}`;
  $('l-az').value = light.az;
  $('l-el').value = light.el;
  $('l-pw').value = light.power;
  $('l-pw-v').textContent = `${light.power} %`;
  $('l-az-v').textContent = `${light.az}°`;
  $('l-el-v').textContent = `${light.el}°`;
  for (const c of $('l-presets').children) c.setAttribute('aria-pressed', c.dataset.p === light.preset);
  thumbs();
  if (!save) return;
  clearTimeout(lightTimer);
  lightTimer = setTimeout(guard(() => api('ui', { light })), 400);
}
function setupView() {
  $('l-presets').append(...Object.entries(LIGHTS).map(([k, p]) => el('button', { 'data-p': k, onclick: () => setLight({ preset: k, el: p.el }) }, p.name)));
  setLight({ preset: 'studio', az: 40, el: 47, power: 100, ...(LIGHTS[state.ui.light?.preset] ? state.ui.light : {}) }, false);
  viewer.onFace = h => uvOn && (uvLock(h ? [h] : [], true), true);
  viewer.onMove = thumbs;
  const c = $('canvas'), free = () => { if (shot) shot.game = false; };
  c.addEventListener('pointermove', e => { if (uvOn && !e.buttons) uvHover(() => { const h = viewer.hit(e); return h ? [h] : []; }, true); });
  c.addEventListener('pointerdown', free);
  c.parentElement.addEventListener('wheel', free, { capture: true, passive: true });
  new ResizeObserver(() => { if (shot) { drawFrame(); thumbs(); } }).observe(c.parentElement);
}
$('l-az').oninput = () => setLight({ az: +$('l-az').value });
$('l-el').oninput = () => setLight({ el: +$('l-el').value });
$('l-pw').oninput = () => setLight({ power: +$('l-pw').value });
$('t-light').onclick = () => { $('light').hidden = !$('light').hidden; $('t-light').setAttribute('aria-pressed', !$('light').hidden); };

// ---------------------------------------------------------------- texture mapping
const MAPS = { diffuseMap: 'Couleur (AM)', normalMap: 'Relief (ANM)', metallicGlossMap: 'Brillance et métal (GMM)', excludeMaskAndAOMap: 'Occlusion (AO)' };
const HINT = 'Passe la souris sur le char ou sur la texture. Clic sur une face : bloquer la sélection. Molette : zoom, glisser : déplacer.';
let uvOn = false, uvLocked = false, uvKey = '', uvLoaded = '', uvSeq = 0, uvNext = null, uvWait = false;
const uvMap = new UVMap($('uv-canvas'), p => { if (uvOn) uvHover(() => p ? viewer.under(uvKey, ...p) : [], false); }, p => uvLock(viewer.head ? viewer.under(uvKey, ...p) : [], false));
function openUV(on) {
  uvOn = on;
  $('uv').hidden = !on;
  if (viewer) {
    $('config').hidden = on || !tank;
    $('grip').hidden = !on && !tank;
    panelWidth(on ? Math.max(state.ui.panel, 620) : state.ui.panel); // la texture a besoin de place ; la largeur choisie est rendue à la fermeture
  }
  $('t-uv').setAttribute('aria-pressed', on);
  $('pick').hidden = true;
  if (on) uvReset(); else if (viewer) uvMark([]);
}
$('t-uv').onclick = () => openUV(!uvOn);
$('uv-close').onclick = () => openUV(false);
/** À chaque nouveau modèle : la liste des matériaux change. */
function uvReset() {
  if (!uvOn) return;
  const m = Object.entries(viewer.head?.materials || {}).filter(([, d]) => Object.keys(d.textures).length);
  uvLoaded = '';
  uvSeq++;
  uvMark([]);
  fill($('uv-mat'), m.map(([k, d]) => [k, d.identifier]));
  $('uv-info').textContent = m.length ? HINT : 'Choisis un char pour voir ses textures.';
  if (m.length) return uvMaterial(m.some(([k]) => k === uvKey) ? uvKey : m[0][0]);
  uvKey = '';
  $('uv-tex').replaceChildren();
  uvMap.setImage(null, true);
}
function uvMaterial(key) {
  const was = $('uv-tex').value, names = Object.keys(viewer.head.materials[key].textures);
  uvKey = key;
  $('uv-mat').value = key;
  fill($('uv-tex'), names.map(k => [k, MAPS[k] || k]), names.includes(was) ? was : names.includes('diffuseMap') ? 'diffuseMap' : names[0]);
  uvTexture();
}
const uvTexture = guard(async () => {
  const path = viewer.head?.materials[uvKey]?.textures[$('uv-tex').value];
  if (!path || path === uvLoaded) return;
  const mine = ++uvSeq;
  try {
    const im = await createImageBitmap(await (await request(`/texture?flat=1&p=${encodeURIComponent(path)}&s=${encodeURIComponent(source)}`)).blob());
    if (mine !== uvSeq) return;
    const first = !uvLoaded;
    uvLoaded = path;
    $('uv-tex').title = path;
    uvMap.setImage(im, first);
  } catch (e) {
    if (mine !== uvSeq) return;
    uvLoaded = '';
    uvMap.setImage(null);
    throw e;
  }
});
$('uv-mat').onchange = () => { uvMark([]); uvMaterial($('uv-mat').value); };
$('uv-tex').onchange = uvTexture;
/** Clic : bloque la sélection sur une face, ou la libère si le clic est tombé à côté. */
function uvLock(hits, follow) {
  uvNext = null;
  uvMark(hits, follow);
  if (!viewer.marks.length) return;
  uvLocked = true;
  $('uv').classList.add('locked');
  $('uv-info').textContent += '. Sélection bloquée : clique à côté du char pour la libérer.';
}
/** Une seule recherche par image affichée, quelle que soit la vitesse de la souris. */
function uvHover(find, follow) {
  if (uvLocked) return;
  if (!uvWait) requestAnimationFrame(() => { uvWait = false; const f = uvNext; uvNext = null; if (f && uvOn && !uvLocked && viewer.head) uvMark(f(), follow); });
  uvWait = true;
  uvNext = find;
}
function uvMark(hits, follow) {
  uvLocked = false;
  $('uv').classList.remove('locked');
  const h = hits[0], g = h?.object.geometry.groups.findIndex(x => h.faceIndex * 3 >= x.start && h.faceIndex * 3 < x.start + x.count);
  const d = h?.object.userData;
  if (!h || !Object.keys(d.mats[g].textures).length) {
    viewer.highlight([]);
    uvMap.show([]);
    if (uvOn && viewer.head) $('uv-info').textContent = HINT;
    return;
  }
  if (d.keys[g] !== uvKey) uvMaterial(d.keys[g]);
  const isle = viewer.island(h.object, h.faceIndex), uv = viewer.uvs(h.object, [h.faceIndex]), im = uvMap.image;
  viewer.highlight([{ mesh: h.object, faces: isle }, ...hits.map(x => ({ mesh: x.object, faces: [x.faceIndex], strong: true }))]);
  uvMap.show([{ uv: viewer.uvs(h.object, isle) }, { uv, strong: true }], follow);
  const mid = i => (uv[i] + uv[i + 2] + uv[i + 4]) / 3, s = isle.length > 1 ? 's' : '';
  $('uv-info').textContent = `${partName(d.part)}, ${d.mats[g].identifier}${im ? `, pixel ${Math.round(mid(0) * im.width)} x ${Math.round(mid(1) * im.height)}` : ''}, morceau de ${isle.length} triangle${s}${hits.length > 1 ? `, utilisé ${hits.length} fois sur le char` : ''}`;
}

// ---------------------------------------------------------------- icône et capture
const SIZES = ['420x307', '380x304', '190x152', '120x96', '160x100', '124x31'];
let shot = null, shotKind = 'icon', thumbTimer;
const photoSize = () => $('sh-size').value ? $('sh-size').value.split('x').map(Number) : ['sh-w', 'sh-h'].map(i => Math.min(8192, Math.max(16, Math.round(+$(i).value) || 16)));
function openShot(on) {
  if (!on && !shot) return;
  $('shot').hidden = $('frame').hidden = !on;
  $('back-opts').hidden = on || mode !== 'back' || !project;
  $('t-shot').setAttribute('aria-pressed', on);
  $('pick').hidden = true;
  shot = on ? { ratio: 420 / 307, fov: 24, shadow: $('sh-shadow').checked, game: false, yaw: 0, pitch: 0 } : null;
  viewer.setShot(shot);
  if (on) aim(0, 0);
  if (on) { setKind('icon'); gameAngle(); } else viewer.reset();
}
function setKind(k) {
  shotKind = k;
  for (const b of document.querySelectorAll('[data-shot]')) b.setAttribute('aria-pressed', b.dataset.shot === k);
  $('sh-icon').hidden = k !== 'icon';
  $('sh-photo').hidden = k !== 'photo';
  $('sh-custom').hidden = !!$('sh-size').value;
  $('sh-out').replaceChildren();
  const [w, h] = k === 'icon' ? [420, 307] : photoSize();
  shot.ratio = w / h;
  viewer.lens();
  viewer.draw();
  drawFrame();
  thumbs();
}
function drawFrame() {
  const f = viewer.frame();
  $('frame').style.cssText = `left:${f.x}px;top:${f.y}px;width:${f.w}px;height:${f.h}px`;
}
function gameAngle() {
  viewer.gameAngle();
  $('sh-fov').value = shot.fov;
  $('sh-fov-v').textContent = `${shot.fov}°`;
  thumbs();
}
/** Petites icônes à leur taille réelle, refaites quand la vue se stabilise. */
function thumbs() {
  clearTimeout(thumbTimer);
  if (!shot || shotKind !== 'icon') return;
  thumbTimer = setTimeout(() => {
    if (shot && viewer.head) $('sh-thumbs').replaceChildren(...['160x100', '120x96', '124x31'].map(s => { const c = viewer.icon(s); c.title = s; return c; }));
  }, 180);
}
async function png(canvas) {
  const blob = await new Promise(ok => canvas.toBlob(ok, 'image/png'));
  if (!blob) throw new Error("L'image est trop grande pour ta carte graphique.");
  const url = await new Promise(ok => { const r = new FileReader(); r.onload = () => ok(r.result); r.readAsDataURL(blob); });
  return url.slice(url.indexOf(',') + 1);
}
const ready = () => { if (!viewer.head || !project) throw new Error("Choisis d'abord un projet et attends son aperçu."); };
$('t-shot').onclick = guard(() => { if (!shot) ready(); openShot(!shot); });
document.querySelectorAll('[data-shot]').forEach(b => { b.onclick = () => setKind(b.dataset.shot); });
$('sh-close').onclick = () => openShot(false);
$('sh-game').onclick = gameAngle;
$('sh-fov').oninput = () => {
  const old = viewer.camera.fov;
  shot.fov = +$('sh-fov').value;
  shot.game = false;
  viewer.moved = true;
  $('sh-fov-v').textContent = `${shot.fov}°`;
  viewer.lens(old);
  viewer.draw();
  thumbs();
};
function aim(yaw, pitch) {
  Object.assign(shot, { yaw, pitch });
  $('sh-yaw').value = yaw;
  $('sh-pitch').value = pitch;
  $('sh-yaw-v').textContent = `${yaw}°`;
  $('sh-pitch-v').textContent = `${pitch}°`;
  viewer.aim();
  thumbs();
}
$('sh-yaw').oninput = $('sh-pitch').oninput = () => aim(+$('sh-yaw').value, +$('sh-pitch').value);
$('sh-straight').onclick = () => aim(0, 0);
$('sh-shadow').onchange = () => { shot.shadow = $('sh-shadow').checked; viewer.ground(); viewer.draw(); thumbs(); };
$('sh-size').onchange = $('sh-w').onchange = $('sh-h').onchange = () => setKind('photo');
async function shotRun(text, work) {
  ready();
  const wait = el('p', { class: 'muted' }, text);
  $('sh-out').replaceChildren(wait);
  $('sh-install').disabled = $('sh-save').disabled = true;
  try { await work(); } finally { wait.remove(); $('sh-install').disabled = $('sh-save').disabled = false; }
}
function shotDone(title, text, path) {
  $('sh-out').replaceChildren(el('p', { class: 'ok' }, title), el('p', { class: 'muted' }, text), el('button', { onclick: guard(() => api('reveal', { path })) }, 'Ouvrir dans le dossier'));
  $('sh-out').scrollIntoView({ block: 'nearest' });
}
$('sh-install').onclick = guard(() => shotRun('Installation de l\'icône...', async () => {
  const images = {};
  for (const s of SIZES) images[s] = await png(viewer.icon(s));
  const r = await api('icon', { tank_id: project.tank.id, images });
  shotDone('Icône installée. Redémarre le jeu pour la voir.', `6 tailles pour ${project.tank.name}.${r.backups ? ` ${r.backups} fichiers existants sauvegardés.` : ''} Pour la retirer : onglet Mods installés.`, r.folder);
}));
$('sh-save').onclick = guard(() => shotRun('Enregistrement...', async () => {
  const [w, h] = photoSize();
  const r = await api('capture', { name: project.label, image: await png(viewer.capture(viewer.frame(), w, h, false)) });
  shotDone('Capture enregistrée', r.path, r.path);
}));

// ---------------------------------------------------------------- apparence
const COLORS = ['bg', 'panel', 'text', 'accent'];
let theme, themeTimer, imageUrl = '';
function setTheme(change, save = true) {
  theme = { ...theme, ...change };
  applyTheme(theme, document.documentElement);
  themeGuide();
  for (const c of COLORS) $(`th-${c}`).value = theme[c];
  $('th-opacity').value = theme.opacity;
  $('th-opacity-v').textContent = `${theme.opacity} %`;
  $('th-warn').hidden = readable(theme);
  $('backdrop').style.opacity = theme.opacity / 100;
  for (const b of $('th-list').children) b.setAttribute('aria-pressed', COLORS.every(c => THEMES[b.dataset.t][c] === theme[c]));
  if (!save) return;
  clearTimeout(themeTimer);
  themeTimer = setTimeout(guard(() => api('ui', { theme })), 400);
}
function themeGuide() {
  const root = document.querySelector('#tab-help iframe').contentDocument?.documentElement;
  if (theme && root) applyTheme(theme, root);
}
document.querySelector('#tab-help iframe').addEventListener('load', themeGuide);
async function showImage(on) {
  const url = on ? URL.createObjectURL(await (await request('/background')).blob()) : '';
  URL.revokeObjectURL(imageUrl);
  imageUrl = url;
  $('backdrop').style.backgroundImage = on ? `url(${url})` : '';
  $('backdrop').hidden = !on;
  document.body.classList.toggle('image', on);
  $('th-noimage').hidden = $('th-op').hidden = !on;
}
async function setupTheme() {
  $('th-list').append(...Object.entries(THEMES).map(([n, t]) => el('button', { 'data-t': n, onclick: () => setTheme(t) }, el('i', { style: `background:${t.accent};border-color:${t.panel}` }), n)));
  setTheme({ ...DEFAULT, ...state.ui.theme }, false);
  await guard(() => showImage(state.ui.background))();
}
for (const c of COLORS) $(`th-${c}`).oninput = () => setTheme({ [c]: $(`th-${c}`).value });
$('th-opacity').oninput = () => setTheme({ opacity: +$('th-opacity').value });
$('th-image').onclick = guard(async () => {
  const { path } = await api('pick', { kind: 'image' });
  if (!path) return;
  await api('background', { path });
  await showImage(true);
});
$('th-noimage').onclick = guard(async () => { await api('background', { remove: true }); await showImage(false); });
$('th-reset').onclick = guard(async () => { setTheme(DEFAULT); await api('background', { remove: true }); await showImage(false); });

// ---------------------------------------------------------------- démarrage
guard(async () => {
  state = await api('state');
  await setupTheme();
  fill($('f-class'), [['', 'Tous les types'], ...Object.entries(state.classes)]);
  $('tiers').append(...ROMAN.slice(1).map((r, i) => el('button', { 'aria-pressed': 'false', onclick: e => {
    const t = i + 1;
    F.tiers.has(t) ? F.tiers.delete(t) : F.tiers.add(t);
    e.currentTarget.setAttribute('aria-pressed', F.tiers.has(t));
    refresh();
  } }, r)));
  renderState();
  panelWidth(state.ui.panel);
  viewer = new Viewer($('canvas'), async p => (await request(`/texture?p=${encodeURIComponent(p)}&s=${encodeURIComponent(source)}`)).arrayBuffer(), picked);
  window.viewer = viewer;
  setupView();
  if (!state.suggested) { tab('settings'); return; }
  try { await openGame(state.suggested); } catch (e) { tab('settings'); throw e; }
})();
