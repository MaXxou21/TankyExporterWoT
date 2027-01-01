import * as THREE from 'three';
import { OrbitControls } from './lib/OrbitControls.js';
import { DDSLoader } from './lib/DDSLoader.js';
import { RoomEnvironment } from './lib/RoomEnvironment.js';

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
    this.scene.environment = pm.fromScene(new RoomEnvironment(), 0.04).texture;
    this.scene.environmentIntensity = 0.7;
    const sun = new THREE.DirectionalLight(0xfff1dc, 2.4);
    sun.position.set(6, 10, -7);
    this.scene.add(sun);
    this.camera = new THREE.PerspectiveCamera(35, 1, 0.05, 200);
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = true;
    this.controls.addEventListener('change', () => this.draw());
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

  draw() {
    if (this.queued) return;
    this.queued = true;
    requestAnimationFrame(() => {
      this.queued = false;
      this.controls.update();
      this.renderer.render(this.scene, this.camera);
      if (this.controls.autoRotate) this.draw();
    });
  }

  resize() {
    const b = this.canvas.parentElement.getBoundingClientRect();
    if (!b.width || !b.height) return;
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.renderer.setSize(b.width, b.height, false);
    this.camera.aspect = b.width / b.height;
    this.camera.updateProjectionMatrix();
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
  }

  /** `buf` : scène binaire de l'API. Renvoie l'en-tête. */
  load(buf, keepCamera) {
    this.clear();
    const n = new DataView(buf).getUint32(0, true);
    const head = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 4, n)));
    const base = 4 + n;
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
        mesh.userData = { part: p.part, name: me.name, tris: me.tris, mats: me.groups.map(x => head.materials[x[2]]) };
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
    if (!keepCamera) this.reset();
    this.draw();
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
    const box = new THREE.Box3();
    this.root.traverse(o => { if (o.isMesh) box.expandByObject(o); });
    if (box.isEmpty()) return;
    // Recule juste assez pour que les huit coins de la boîte tiennent dans l'image.
    const c = box.getCenter(new THREE.Vector3()), dir = new THREE.Vector3(0.62, 0.34, -0.8).normalize();
    const right = new THREE.Vector3(0, 1, 0).cross(dir).normalize(), up = dir.clone().cross(right);
    const ty = Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2)) * 0.88, tx = ty * this.camera.aspect;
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

  pick(e) {
    const b = this.canvas.getBoundingClientRect(), ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2((e.clientX - b.left) / b.width * 2 - 1, 1 - (e.clientY - b.top) / b.height * 2), this.camera);
    const meshes = [];
    for (const g of Object.values(this.parts)) if (g.visible) meshes.push(...g.children.filter(o => o.isMesh));
    const hit = ray.intersectObjects(meshes, false)[0];
    this.onPick(hit && { ...hit.object.userData, mat: hit.object.userData.mats[hit.face.materialIndex] });
  }
}
