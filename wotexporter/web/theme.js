/** Thèmes de l'application : quatre couleurs, tout le reste en découle (voir style.css). */
export const THEMES = {
  'Tanky': { bg: '#15181b', panel: '#1c2024', text: '#e9ecee', accent: '#d9b44a' },
  'Acier': { bg: '#101820', panel: '#172330', text: '#e6eef5', accent: '#5fb0e8' },
  'Forêt': { bg: '#121a14', panel: '#1a251c', text: '#e8efe6', accent: '#93c464' },
  'Désert': { bg: '#211a13', panel: '#2d241a', text: '#f3eadc', accent: '#e39a4f' },
  'Rubis': { bg: '#1a1214', panel: '#25191c', text: '#f2e8ea', accent: '#e8697a' },
  'Clair': { bg: '#eef0f2', panel: '#ffffff', text: '#1d2329', accent: '#a87400' },
};
export const DEFAULT = { ...THEMES.Tanky, opacity: 35 };

const lum = hex => {
  const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};

/** `root` : élément racine de la page principale ou du guide. */
export function applyTheme(t, root) {
  const light = lum(t.bg) > 0.3, ink = lum(t.accent) > 0.22 ? '#16130a' : '#ffffff';
  for (const k of ['bg', 'panel', 'text', 'accent']) root.style.setProperty(`--${k}`, t[k]);
  root.style.setProperty('--accent-ink', ink);
  root.style.colorScheme = light ? 'light' : 'dark';
  root.classList.toggle('light', light);
}

/** Vrai si le texte reste lisible sur les panneaux (contraste WCAG d'au moins 4,5). */
export function readable(t) {
  const [a, b] = [lum(t.text), lum(t.panel)].sort((x, y) => y - x);
  return (a + 0.05) / (b + 0.05) >= 4.5;
}
