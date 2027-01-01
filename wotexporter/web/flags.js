/** Drapeaux dessinés en SVG : Windows n'affiche pas les drapeaux en emoji. */
const rect = (x, y, w, h, c) => `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${c}"/>`;
const rows = (...c) => c.map((k, i) => rect(0, i * 20 / c.length, 30, 20 / c.length, k)).join('');
const cols = (...c) => c.map((k, i) => rect(i * 30 / c.length, 0, 30 / c.length, 20, k)).join('');
const star = (x, y, r, c, turn = 0) => `<polygon fill="${c}" points="${Array.from({ length: 10 }, (_, i) => {
  const a = Math.PI * i / 5 + turn, d = i % 2 ? r * 0.38 : r;
  return `${(x + d * Math.sin(a)).toFixed(2)},${(y - d * Math.cos(a)).toFixed(2)}`;
}).join(' ')}"/>`;

const FLAGS = {
  ussr: rect(0, 0, 30, 20, '#cc1f1f') + star(7, 3.6, 1.8, '#ffd84a')
    + '<path d="M8.2 6.2a4 4 0 1 1-5 5.6M3 13.4l1.4-1.4M4.4 7.6l5.2 5.4M3.4 8.6l2-2" fill="none" stroke="#ffd84a" stroke-width="1.2"/>',
  germany: rows('#1a1a1a', '#d3202a', '#f6c61c'),
  usa: rows(...Array.from({ length: 13 }, (_, i) => i % 2 ? '#fff' : '#b8283a')) + rect(0, 0, 13, 10.8, '#2c3a73')
    + [2.2, 5.4, 8.6].map(y => [2, 5, 8, 11].map(x => `<circle cx="${x}" cy="${y}" r=".7" fill="#fff"/>`).join('')).join(''),
  china: rect(0, 0, 30, 20, '#d7261e') + star(5.5, 5.5, 3.2, '#ffde00') + [[10.5, 2], [12.5, 4.3], [12.5, 7.3], [10.5, 9.5]].map(([x, y]) => star(x, y, 1.1, '#ffde00', 0.4)).join(''),
  france: cols('#20409a', '#fff', '#e0303c'),
  uk: rect(0, 0, 30, 20, '#1f2f6b') + '<path d="M0 0l30 20M30 0L0 20" stroke="#fff" stroke-width="4"/><path d="M0 0l30 20M30 0L0 20" stroke="#c8202f" stroke-width="1.6"/>'
    + rect(12, 0, 6, 20, '#fff') + rect(0, 7, 30, 6, '#fff') + rect(13.2, 0, 3.6, 20, '#c8202f') + rect(0, 8.2, 30, 3.6, '#c8202f'),
  japan: rect(0, 0, 30, 20, '#fff') + '<circle cx="15" cy="10" r="5.6" fill="#bc1f35"/>',
  czech: rows('#fff', '#d3202a') + '<path d="M0 0l15 10L0 20z" fill="#1f4484"/>',
  sweden: rect(0, 0, 30, 20, '#1b5c9e') + rect(9, 0, 4, 20, '#f8cb2e') + rect(0, 8, 30, 4, '#f8cb2e'),
  poland: rows('#fff', '#d3203c'),
  italy: cols('#1b8a46', '#fff', '#cf2b37'),
};

/** Élément prêt à insérer, ou null si la nation est inconnue. */
export function flag(nation) {
  if (!FLAGS[nation]) return null;
  const t = document.createElement('template');
  t.innerHTML = `<svg class="flag" viewBox="0 0 30 20" aria-hidden="true">${FLAGS[nation]}</svg>`;
  return t.content.firstChild;
}
