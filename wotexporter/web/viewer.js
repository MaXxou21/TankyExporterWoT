import * as THREE from 'three';
import { OrbitControls } from './lib/OrbitControls.js';
import { DDSLoader } from './lib/DDSLoader.js';
import { RoomEnvironment } from './lib/RoomEnvironment.js';
import { LIGHTS, ambient, sky } from './lights.js';

const FOV = 35, ICON = [420, 307];
/** Caméra des icônes du jeu, retrouvée en superposant des modèles aux icônes d'origine : la même pour tous les chars. */
const GAME = { yaw: 214, pitch: 36, fov: 24, height: 8.9, x: 0.55, y: 0.42 };
/** Chaque taille est un recadrage fixe de la 420x307 (échelle, décalage), mesuré sur les icônes d'origine. */
const CROPS = { '420x307': [1, 0, 0], '380x304': [0.76, 20, 52], '190x152': [0.38, 10, 26], '120x96': [0.24, 6, 16], '160x100': [0.52, -28, -27], '124x31': [0.264, -20, -21] };

/** DDS : DXT par le chargeur de three.js, BC7 (absent de celui-ci) à la main. */
function parseDDS(buf) {
  const h = new DataView(buf);
  if (h.getUint32(84, true) !== 0x30315844 || ![98, 99].includes(h.getUint32(128, true))) return new DDSLoader().parse(buf, true);
  const height = h.getUint32(12, true), width = h.getUint32(16, true), count = Math.max(1, h.getUint32(28, true)), mipmaps = [];
  let at = 148;
  for (let i = 0; i < count; i++) {
    const w = Math.max(1, width >> i), he = Math.max(1, height >> i), size = Math.ceil(w / 4) * Math.ceil(he / 4) * 16;
    if (at + size > buf.byteLength) break;
    mipmaps.push({ data: new Uint8Array(buf, at, size), width: w, height: he });
    at += size;
  }
  return { mipmaps, width, height, format: THREE.RGBA_BPTC_Format, mipmapCount: mipmaps.length };
}

/** Affiche un char avec les vraies textures DDS du jeu (le GPU les lit directement). */
export class Viewer {
  constructor(canvas, fetchTexture, onPick) {
    this.canvas = canvas;
    this.fetchTexture = fetchTexture;
    this.onPick = onPick;
    const r = this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    r.toneMapping = THREE.ACESFilmicToneMapping;
    r.toneMappingExposure = 1.25;
    this.scene = new THREE.Scene();
    const pm = new THREE.PMREMGenerator(r);
    this.pm = pm;
    this.envs = { studio: pm.fromScene(new RoomEnvironment(), 0.04).texture };
    this.sun = new THREE.DirectionalLight();
    this.scene.add(this.sun);
    this.camera = new THREE.PerspectiveCamera(FOV, 1, 0.05, 200);
    this.camera.position.set(6, 4, -8);
    // Molette : même pas qu'à l'origine, mais la distance rejoint sa cible en douceur. Le centre ne bouge pas.
    canvas.addEventListener('wheel', e => {
      e.preventDefault();
      e.stopImmediatePropagation();
      const px = e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 300 : 1);
      this.goal = Math.min(300, Math.max(0.5, (this.goal ?? this.distance()) * Math.pow(0.95, -px / 100)));
      this.moved = true;
      this.draw();
    }, { capture: true, passive: false });
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = true;
    this.controls.addEventListener('change', () => { this.draw(); this.onMove?.(); });
    this.controls.addEventListener('start', () => { this.moved = true; });
    this.root = new THREE.Group();
    this.scene.add(this.root);
    this.cache = new Map();
    this.parts = {};
    this.wire = this.hp = false;
    this.seq = 0;
    new ResizeObserver(() => this.resize()).observe(canvas.parentElement);
    let down = null;
    canvas.addEventListener('pointerdown', e => { down = [e.clientX, e.clientY]; });
    canvas.addEventListener('pointerup', e => {
      if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 4) this.pick(e);
    });
    this.resize();
  }

  distance() { return this.camera.position.distanceTo(this.controls.target); }

  draw() {
    if (this.queued) return;
    this.queued = true;
    requestAnimationFrame(now => {
      this.queued = false;
      const dt = Math.min(0.05, (now - (this.last ?? now)) / 1000) || 1 / 60;
      this.last = now;
      if (this.goal != null) {
        const d = this.distance(), next = d * Math.pow(this.goal / d, 1 - Math.exp(-dt * 11)), end = Math.abs(next / this.goal - 1) < 5e-4;
        this.camera.position.sub(this.controls.target).setLength(end ? this.goal : next).add(this.controls.target);
        if (end) this.goal = null;
      }
      this.controls.update();
      this.render();
      if (this.controls.autoRotate || this.goal != null) this.draw();
    });
  }

  render() {
    // Plans de coupe ajustés à la distance : avec un petit champ de vision, la caméra est très loin du char.
    const d = this.distance(), near = Math.max(0.05, d - 30), far = d + 60;
    if (Math.abs(near - this.camera.near) > 0.01 || Math.abs(far - this.camera.far) > 1) {
      this.camera.near = near;
      this.camera.far = far;
      this.camera.updateProjectionMatrix();
    }
    this.renderer.render(this.scene, this.camera);
  }

  /** az : 0 = soleil devant le char, 90 = sur le côté ; el : hauteur en degrés ; power : intensité en %. */
  setLight({ preset, az, el, power = 100 }) {
    const p = LIGHTS[preset] || LIGHTS.studio, a = THREE.MathUtils.degToRad(az), e = THREE.MathUtils.degToRad(el);
    this.sun.position.set(Math.sin(a) * Math.cos(e), Math.sin(e), -Math.cos(a) * Math.cos(e)).multiplyScalar(14);
    if (!p.sun) {
      this.sun.color.set(0xfff1dc);
      this.sun.intensity = 2.4;
      this.scene.environment = this.envs.studio;
      this.scene.environmentIntensity = 0.7;
    } else {
      const k = ambient(p), total = 5.2;
      this.sun.color.setRGB(...p.sun);
      this.sun.intensity = total * (1 - k) / (0.2126 * p.sun[0] + 0.7152 * p.sun[1] + 0.0722 * p.sun[2]);
      this.scene.environment = this.envs[preset] ||= this.skyMap(p);
      this.scene.environmentIntensity = total * k / Math.PI;
    }
    this.sun.intensity *= power / 100;
    this.scene.environmentIntensity *= power / 100;
    this.draw();
  }

  skyMap(p) {
    const geo = new THREE.SphereGeometry(10, 32, 24), y = geo.attributes.position, c = new Float32Array(y.count * 3);
    for (let i = 0; i < y.count; i++) c.set(sky(p, y.getY(i) / 10), i * 3);
    geo.setAttribute('color', new THREE.BufferAttribute(c, 3));
    const s = new THREE.Scene(), m = new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.BackSide, toneMapped: false });
    s.add(new THREE.Mesh(geo, m));
    const t = this.pm.fromScene(s).texture;
    geo.dispose();
    m.dispose();
    return t;
  }

  resize() {
    const b = this.canvas.parentElement.getBoundingClientRect();
    if (!b.width || !b.height) return;
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.renderer.setSize(b.width, b.height, false);
    this.size = [b.width, b.height];
    this.camera.aspect = b.width / b.height;
    this.lens();
    if (this.moved) this.draw(); else this.reset(); // tant que la vue n'a pas été tournée, le char reste cadré en entier
  }

  async texture(path, srgb) {
    const key = path.toLowerCase();
    if (!this.cache.has(key)) {
      this.cache.set(key, (async () => {
        const d = parseDDS(await this.fetchTexture(path));
        if (!d.format || !d.mipmaps?.length) throw new Error('format DDS non géré');
        const t = new THREE.CompressedTexture(d.mipmaps, d.width, d.height, d.format);
        t.wrapS = t.wrapT = THREE.RepeatWrapping;
        t.magFilter = THREE.LinearFilter;
        t.minFilter = d.mipmapCount > 1 ? THREE.LinearMipmapLinearFilter : THREE.LinearFilter;
        t.anisotropy = 8;
        if (srgb) t.colorSpace = THREE.SRGBColorSpace;
        t.needsUpdate = true;
        return t;
      })());
    }
    return this.cache.get(key);
  }

  material(def, seq) {
    const m = new THREE.MeshStandardMaterial({ color: 0x8b8d84, roughness: 0.65, metalness: 0.1, side: def.doubleSided ? THREE.DoubleSide : THREE.FrontSide });
    m.normalScale.set(1, -1); // v des UV orienté vers le bas
    m.onBeforeCompile = s => {
      // ANM : X dans l'alpha, Y dans le vert, rouge = découpe. GMM : rouge = brillance, vert = métal.
      s.fragmentShader = s.fragmentShader
        .replace('#include <normal_fragment_maps>', THREE.ShaderChunk.normal_fragment_maps.replace(
          /vec3 mapN = texture2D\( normalMap, vNormalMapUv \)\.xyz \* 2\.0 - 1\.0;/,
          `vec4 anm = texture2D( normalMap, vNormalMapUv );
           ${def.alphaTest ? 'if ( anm.r < 0.25 ) discard;' : ''}
           vec3 mapN = vec3( anm.a * 2.0 - 1.0, anm.g * 2.0 - 1.0, 0.0 );
           mapN.z = sqrt( max( 0.0, 1.0 - dot( mapN.xy, mapN.xy ) ) );`))
        .replace('#include <roughnessmap_fragment>', THREE.ShaderChunk.roughnessmap_fragment.replace('*= texelRoughness.g', '*= clamp( 1.0 - texelRoughness.r, 0.05, 1.0 )'))
        .replace('#include <metalnessmap_fragment>', THREE.ShaderChunk.metalnessmap_fragment.replace('*= texelMetalness.b', '*= texelMetalness.g'));
    };
    m.customProgramCacheKey = () => 'wot' + def.alphaTest;
    const set = (path, srgb, apply) => path && this.texture(path, srgb).then(t => {
      if (seq !== this.seq) return;
      apply(t); m.needsUpdate = true; this.draw();
    }).catch(() => {});
    set(def.textures.diffuseMap, true, t => { m.map = t; m.color.set(0xffffff); });
    set(def.textures.normalMap, false, t => { m.normalMap = t; });
    set(def.textures.metallicGlossMap, false, t => { m.roughnessMap = m.metalnessMap = t; m.roughness = m.metalness = 1; });
    return m;
  }

  clear() {
    this.seq++;
    this.root.traverse(o => { o.geometry?.dispose(); [o.material].flat().forEach(m => m?.dispose()); });
    this.root.clear();
    for (const p of this.cache.values()) p.then(t => t.dispose(), () => {});
    this.cache.clear();
    this.parts = {};
    this.head = null;
    this.highlight([]);
    this.ground();
  }

  /** `buf` : scène binaire de l'API. Renvoie l'en-tête. */
  load(buf, keepCamera) {
    this.clear();
    const n = new DataView(buf).getUint32(0, true);
    const head = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 4, n)));
    const base = 4 + n;
    this.head = head;
    const mats = {};
    for (const [k, d] of Object.entries(head.materials)) mats[k] = this.material(d, this.seq);
    for (const p of head.parts) {
      const g = new THREE.Group();
      g.position.fromArray(p.offset);
      for (const me of p.meshes) {
        const geo = new THREE.BufferGeometry();
        const f = ([at, len]) => new Float32Array(buf, base + at, len);
        geo.setAttribute('position', new THREE.BufferAttribute(f(me.pos), 3));
        geo.setAttribute('normal', new THREE.BufferAttribute(f(me.nrm), 3));
        geo.setAttribute('uv', new THREE.BufferAttribute(f(me.uv), 2));
        geo.setIndex(new THREE.BufferAttribute(new Uint32Array(buf, base + me.idx[0], me.idx[1]), 1));
        me.groups.forEach(([s, c], i) => geo.addGroup(s, c, i));
        const mesh = new THREE.Mesh(geo, me.groups.map(x => mats[x[2]]));
        mesh.userData = { part: p.part, name: me.name, tris: me.tris, mats: me.groups.map(x => head.materials[x[2]]), keys: me.groups.map(x => x[2]) };
        g.add(mesh);
        const wire = new THREE.LineSegments(new THREE.WireframeGeometry(geo), new THREE.LineBasicMaterial({ color: 0xf2d06b, transparent: true, opacity: 0.28 }));
        wire.userData.wire = true;
        wire.visible = this.wire;
        g.add(wire);
      }
      for (const h of p.locators) {
        const s = this.label(h.name);
        s.position.fromArray(h.pos);
        s.visible = this.hp;
        g.add(s);
      }
      this.parts[p.part] = g;
      this.root.add(g);
    }
    this.aim();
    this.ground();
    if (!keepCamera) this.reset();
    this.draw();
    this.onMove?.();
    return head;
  }

  label(text) {
    const c = document.createElement('canvas'), x = c.getContext('2d');
    x.font = '26px Segoe UI';
    c.width = Math.ceil(x.measureText(text).width) + 40; c.height = 38;
    x.font = '26px Segoe UI';
    x.fillStyle = '#14171ae0'; x.fillRect(0, 0, c.width, 38);
    x.fillStyle = '#f2d06b'; x.beginPath(); x.arc(16, 19, 6, 0, 7); x.fill();
    x.fillText(text, 30, 28);
    const t = new THREE.CanvasTexture(c);
    t.colorSpace = THREE.SRGBColorSpace;
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: t, depthTest: false, sizeAttenuation: false, toneMapped: false }));
    s.scale.set(c.width / 2400, 38 / 2400, 1);
    s.center.set(16 / c.width, 0.5);
    s.renderOrder = 9;
    s.userData.hp = true;
    return s;
  }

  reset() {
    this.moved = false;
    this.goal = null;
    if (this.shot?.game) return this.gameAngle();
    const box = new THREE.Box3();
    this.root.updateMatrixWorld(true);
    this.root.traverse(o => { if (o.isMesh) box.expandByObject(o); });
    if (box.isEmpty()) return;
    // Recule juste assez pour que les huit coins de la boîte tiennent dans l'image.
    const c = box.getCenter(new THREE.Vector3()), dir = new THREE.Vector3(0.62, 0.34, -0.8).normalize();
    const right = new THREE.Vector3(0, 1, 0).cross(dir).normalize(), up = dir.clone().cross(right);
    const ty = Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2)) * 0.88 * (this.shot ? this.frame().h / this.size[1] : 1), tx = ty * (this.shot ? this.shot.ratio : this.camera.aspect);
    let d = 1;
    for (let i = 0; i < 8; i++) {
      const v = new THREE.Vector3(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z).sub(c);
      d = Math.max(d, v.dot(dir) + Math.max(Math.abs(v.dot(right)) / tx, Math.abs(v.dot(up)) / ty));
    }
    this.controls.target.copy(c);
    this.camera.position.copy(c).addScaledVector(dir, d);
    this.controls.update();
    this.draw();
  }

  toggle(kind) {
    if (kind === 'spin') this.controls.autoRotate = !this.controls.autoRotate;
    else {
      this[kind] = !this[kind];
      this.root.traverse(o => { if (o.userData[kind === 'wire' ? 'wire' : 'hp']) o.visible = this[kind]; });
    }
    this.draw();
    return kind === 'spin' ? this.controls.autoRotate : this[kind];
  }

  show(part, on) { if (this.parts[part]) { this.parts[part].visible = on; this.draw(); } }

  // ---------------------------------------------------------------- icônes et captures
  /** `shot` : { ratio, fov, shadow, game } pendant la prise de vue, sinon null. Le champ de vision est celui du cadre, pas de l'écran. */
  setShot(shot) {
    const before = this.camera.fov;
    this.shot = shot;
    this.aim();
    this.lens(before);
    this.ground();
    this.draw();
  }

  /** Oriente la tourelle (degrés, positif vers la droite) et le canon (positif vers le haut) pendant la prise de vue. N'agit pas sur le mod. */
  aim() {
    const turret = this.parts.Turret, gun = this.parts.Gun, at = n => this.head.parts.find(p => p.part === n).offset;
    const yaw = -THREE.MathUtils.degToRad(this.shot?.yaw || 0), pitch = THREE.MathUtils.degToRad(this.shot?.pitch || 0), up = new THREE.Vector3(0, 1, 0);
    if (turret) turret.rotation.y = yaw;
    if (gun) {
      // Le canon suit la tourelle : il tourne autour du centre de celle-ci, puis s'incline sur son propre axe.
      const pivot = new THREE.Vector3(...(turret ? at('Turret') : at('Gun')));
      gun.position.set(...at('Gun')).sub(pivot).applyAxisAngle(up, yaw).add(pivot);
      gun.rotation.set(pitch, yaw, 0, 'YXZ');
    }
    this.draw();
  }

  /** Cadre de prise de vue, en pixels d'écran, centré. */
  frame(ratio = this.shot.ratio) {
    const [W, H] = this.size, h = Math.min(H * 0.86, W * 0.94 / ratio), w = h * ratio;
    return { x: (W - w) / 2, y: (H - h) / 2, w, h };
  }

  /** Applique le champ de vision. `keep` : ancienne valeur, pour garder le char à la même taille à l'écran. */
  lens(keep) {
    const tan = v => Math.tan(THREE.MathUtils.degToRad(v / 2));
    const fov = this.shot ? THREE.MathUtils.radToDeg(2 * Math.atan(tan(this.shot.fov) * this.size[1] / this.frame().h)) : FOV;
    if (keep) {
      const k = tan(keep) / tan(fov);
      this.camera.position.sub(this.controls.target).multiplyScalar(k).add(this.controls.target);
      if (this.goal != null) this.goal *= k;
    }
    this.camera.fov = fov;
    this.camera.updateProjectionMatrix();
  }

  /** Même angle et même échelle que les icônes du jeu. */
  gameAngle() {
    const rad = THREE.MathUtils.degToRad, a = rad(GAME.yaw), e = rad(GAME.pitch);
    const dir = new THREE.Vector3(Math.sin(a) * Math.cos(e), Math.sin(e), Math.cos(a) * Math.cos(e));
    const right = new THREE.Vector3(0, 1, 0).cross(dir).normalize(), up = dir.clone().cross(right);
    this.goal = null;
    this.moved = false;
    Object.assign(this.shot, { fov: GAME.fov, game: true });
    this.lens();
    this.controls.target.set(0, 1.2, 0).addScaledVector(right, (0.5 - GAME.x) * GAME.height * ICON[0] / ICON[1]).addScaledVector(up, (GAME.y - 0.5) * GAME.height);
    this.camera.position.copy(this.controls.target).addScaledVector(dir, GAME.height / 2 / Math.tan(rad(GAME.fov / 2)));
    this.controls.update();
    this.draw();
  }

  /** Ombre douce sous le char, comme sur les icônes du jeu. */
  ground() {
    if (this.shade) {
      this.scene.remove(this.shade);
      this.shade.geometry.dispose();
      this.shade.material.map.dispose();
      this.shade.material.dispose();
      this.shade = null;
    }
    const box = new THREE.Box3();
    for (const n of ['Chassis', 'Hull']) if (this.parts[n]) box.expandByObject(this.parts[n]);
    if (!this.shot?.shadow || box.isEmpty()) return;
    const c = document.createElement('canvas'), x = c.getContext('2d');
    c.width = c.height = 256;
    x.filter = 'blur(20px)';
    x.fillStyle = '#000c';
    x.fillRect(58, 58, 140, 140);
    const s = box.getSize(new THREE.Vector3()), m = box.getCenter(new THREE.Vector3());
    this.shade = new THREE.Mesh(new THREE.PlaneGeometry(s.x * 256 / 140, s.z * 256 / 140), new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(c), transparent: true, depthWrite: false, toneMapped: false }));
    this.shade.rotation.x = -Math.PI / 2;
    this.shade.position.set(m.x, box.min.y - 0.005, m.z);
    this.scene.add(this.shade);
  }

  /** Image sans fond de `region` (pixels d'écran, peut dépasser du canvas) en w x h. `clean` masque maillage et points d'ancrage. */
  capture(region, w, h, clean) {
    const r = this.renderer, [W, H] = this.size, ratio = r.getPixelRatio(), hidden = [], big = Math.max(w, h);
    const k = Math.max(1, Math.min(Math.round(1680 / big), 8, Math.floor(Math.min(8192, r.capabilities.maxTextureSize) / big)));
    this.scene.traverse(o => { if (o.visible && (o.userData.mark || (clean && (o.userData.wire || o.userData.hp)))) { o.visible = false; hidden.push(o); } });
    const out = document.createElement('canvas');
    try {
      r.setPixelRatio(1);
      r.setSize(w * k, h * k, false);
      this.camera.setViewOffset(W, H, region.x, region.y, region.w, region.h);
      this.render();
      // Rendu plus grand, puis réduit de moitié en moitié : bords nets, sans crénelage.
      let src = this.canvas, cw = w * k, ch = h * k;
      do {
        cw = Math.max(w, Math.round(cw / 2));
        ch = Math.max(h, Math.round(ch / 2));
        const c = cw === w && ch === h ? out : document.createElement('canvas');
        c.width = cw;
        c.height = ch;
        const x = c.getContext('2d');
        x.imageSmoothingQuality = 'high';
        x.drawImage(src, 0, 0, cw, ch);
        src = c;
      } while (src !== out);
    } finally {
      for (const o of hidden) o.visible = true;
      this.camera.clearViewOffset();
      r.setPixelRatio(ratio);
      r.setSize(W, H, false);
      this.render();
    }
    return out;
  }

  /** Icône du jeu, d'après le cadre 420x307 affiché à l'écran. */
  icon(size) {
    const [s, tx, ty] = CROPS[size], [w, h] = size.split('x').map(Number), f = this.frame(ICON[0] / ICON[1]), k = f.w / ICON[0];
    return this.capture({ x: f.x - tx / s * k, y: f.y - ty / s * k, w: w / s * k, h: h / s * k }, w, h, true);
  }

  // ---------------------------------------------------------------- correspondance avec la texture
  meshes() { return Object.values(this.parts).filter(g => g.visible).flatMap(g => g.children.filter(o => o.isMesh)); }

  /** Triangle sous la souris, ou undefined. */
  hit(e) {
    const b = this.canvas.getBoundingClientRect(), ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2((e.clientX - b.left) / b.width * 2 - 1, 1 - (e.clientY - b.top) / b.height * 2), this.camera);
    return ray.intersectObjects(this.meshes(), false)[0];
  }

  /** Numéro de morceau de chaque sommet : deux sommets reliés par des triangles ont le même. */
  islands(mesh) {
    if (mesh.userData.islands) return mesh.userData.islands;
    const idx = mesh.geometry.index.array, up = new Int32Array(mesh.geometry.attributes.position.count).map((_, i) => i);
    const find = i => { while (up[i] !== i) i = up[i] = up[up[i]]; return i; };
    for (let i = 0; i < idx.length; i += 3) {
      const a = find(idx[i]);
      up[find(idx[i + 1])] = a;
      up[find(idx[i + 2])] = a;
    }
    for (let i = 0; i < up.length; i++) up[i] = find(i);
    return mesh.userData.islands = up;
  }

  /** Triangles du même morceau que `face`, avec le même matériau. */
  island(mesh, face) {
    const id = this.islands(mesh), idx = mesh.geometry.index.array, want = id[idx[face * 3]], list = [];
    const g = mesh.geometry.groups.find(x => face * 3 >= x.start && face * 3 < x.start + x.count);
    for (let i = g.start; i < g.start + g.count; i += 3) if (id[idx[i]] === want) list.push(i / 3);
    return list;
  }

  /** Coordonnées de texture des triangles, chacun ramené dans la première répétition. */
  uvs(mesh, faces) {
    const idx = mesh.geometry.index.array, uv = mesh.geometry.attributes.uv.array, list = new Float32Array(faces.length * 6);
    faces.forEach((f, n) => {
      const p = [0, 1, 2].map(j => idx[f * 3 + j] * 2);
      const du = Math.floor(Math.min(...p.map(i => uv[i])) + 1e-4), dv = Math.floor(Math.min(...p.map(i => uv[i + 1])) + 1e-4);
      p.forEach((i, j) => { list[n * 6 + j * 2] = uv[i] - du; list[n * 6 + j * 2 + 1] = uv[i + 1] - dv; });
    });
    return list;
  }

  /** Triangles visibles du matériau `key` qui couvrent le point (u, v) de la texture. */
  under(key, u, v) {
    const found = [];
    if (u < 0 || v < 0 || u > 1 || v > 1) return found;
    for (const mesh of this.meshes()) {
      const idx = mesh.geometry.index.array, uv = mesh.geometry.attributes.uv.array;
      mesh.geometry.groups.forEach((g, n) => {
        if (mesh.userData.keys[n] !== key) return;
        for (let i = g.start; i < g.start + g.count && found.length < 60; i += 3) {
          const a = idx[i] * 2, b = idx[i + 1] * 2, c = idx[i + 2] * 2;
          const x = u + Math.floor(Math.min(uv[a], uv[b], uv[c]) + 1e-4), y = v + Math.floor(Math.min(uv[a + 1], uv[b + 1], uv[c + 1]) + 1e-4);
          const s = (uv[b] - uv[a]) * (y - uv[a + 1]) - (uv[b + 1] - uv[a + 1]) * (x - uv[a]);
          const t = (uv[c] - uv[b]) * (y - uv[b + 1]) - (uv[c + 1] - uv[b + 1]) * (x - uv[b]);
          const w = (uv[a] - uv[c]) * (y - uv[c + 1]) - (uv[a + 1] - uv[c + 1]) * (x - uv[c]);
          if ((s > 0 && t > 0 && w > 0) || (s < 0 && t < 0 && w < 0)) found.push({ object: mesh, faceIndex: i / 3 });
        }
      });
    }
    return found;
  }

  /** Surligne des triangles : liste de { mesh, faces, strong }. */
  highlight(list) {
    for (const o of this.marks || []) { this.scene.remove(o); o.geometry.dispose(); o.material.dispose(); }
    this.marks = list.flatMap(({ mesh, faces, strong }) => {
      const idx = mesh.geometry.index.array, pos = mesh.geometry.attributes.position.array, p = new Float32Array(faces.length * 9);
      faces.forEach((f, n) => { for (let j = 0; j < 3; j++) for (let k = 0; k < 3; k++) p[n * 9 + j * 3 + k] = pos[idx[f * 3 + j] * 3 + k]; });
      const geo = new THREE.BufferGeometry().setAttribute('position', new THREE.BufferAttribute(p, 3));
      const o = [new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: strong ? 0xff8a1f : 0xffd24a, transparent: true, opacity: strong ? 0.85 : 0.3, side: THREE.DoubleSide,
        depthWrite: false, toneMapped: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 }))];
      if (strong) o.push(new THREE.LineSegments(new THREE.WireframeGeometry(geo), new THREE.LineBasicMaterial({ color: 0xffffff, depthTest: false, toneMapped: false })));
      for (const x of o) { x.position.copy(mesh.parent.position); x.quaternion.copy(mesh.parent.quaternion); x.userData.mark = true; x.renderOrder = strong ? 6 : 5; this.scene.add(x); }
      return o;
    });
    this.draw();
  }

  pick(e) {
    const hit = this.hit(e);
    if (this.onFace?.(hit)) return;
    this.onPick(hit && { ...hit.object.userData, mat: hit.object.userData.mats[hit.face.materialIndex] });
  }
}
