/**
 * Ambiances de l'aperçu. Valeurs relevées dans spaces/<map>/environments du jeu (2.4.2.2) :
 * sun : couleur du soleil, el : sa hauteur en degrés, power : sunlightLumMultiplier,
 * sh0 et sh1 : lumière ambiante moyenne, et sa différence entre le ciel et le sol.
 */
export const LIGHTS = {
  studio: { name: 'Studio', el: 47 },
  karelia: { name: 'Carélie', el: 20, sun: [1, 0.725, 0.45], power: 4, sh0: [0.633, 0.584, 0.605], sh1: [0.329, 0.394, 0.586] },
  himmelsdorf: { name: 'Himmelsdorf', el: 18, sun: [0.969, 0.664, 0.415], power: 13, sh0: [1.221, 1.17, 1.362], sh1: [0.899, 1.005, 1.475] },
  malinovka: { name: 'Malinovka', el: 46, sun: [1, 0.784, 0.639], power: 21, sh0: [3.868, 3.83, 4.709], sh1: [0.509, 1.586, 3.234] },
  desert: { name: 'Rivière de sable', el: 26, sun: [1, 0.784, 0.639], power: 30, sh0: [1.928, 2.304, 3.47], sh1: [0.698, 1.587, 3.212] },
  halluf: { name: 'El Halluf', el: 35, sun: [1, 0.784, 0.639], power: 25, sh0: [5.235, 4.71, 5.132], sh1: [-0.348, 1.227, 3.155] },
  mines: { name: 'Mines', el: 11, sun: [0.996, 0.517, 0.199], power: 10, sh0: [0.897, 0.898, 1.055], sh1: [0.395, 0.561, 0.86] },
  mannerheim: { name: 'Ligne Mannerheim', el: 27, sun: [1, 0.587, 0.38], power: 1.6, sh0: [1.466, 1.377, 2.037], sh1: [0.139, 0.183, 0.325] },
  night: { name: 'Avant-poste, nuit', el: 22, sun: [0.31, 0.678, 1], power: 4, sh0: [0.18, 0.406, 0.59], sh1: [0.026, 0.094, 0.206] },
};

const lum = c => 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];

/** Couleur du ciel dans une direction, `y` allant de -1 (sol) à 1 (zénith), ramenée à une luminosité moyenne de 1. */
export function sky(p, y) {
  const k = 1 / lum(p.sh0);
  return p.sh0.map((v, i) => Math.max(0.12 * v, v + 1.73 * y * p.sh1[i]) * k);
}

/** Part de lumière ambiante : forte par temps couvert, faible en plein soleil. Le contraste du jeu est un peu adouci. */
export const ambient = p => 1 / (1 + 0.28 * p.power * lum(p.sun) / (0.886 * lum(p.sh0)));

/** Dégradé de fond assorti au ciel. */
export function backdrop(p) {
  if (!p.sun) return ['#3a4249', '#1a1e22'];
  const c = sky(p, 0.3), m = Math.max(...c), tone = k => `rgb(${c.map(v => Math.round(24 + k * (v / m) ** 1.3)).join(' ')})`;
  return [tone(62), tone(8)];
}
