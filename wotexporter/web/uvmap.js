/** Texture du char à plat, avec les triangles survolés. Coordonnées : (0,0) en haut à gauche, (1,1) en bas à droite. */
export class UVMap {
  constructor(canvas, onHover, onClick) {
    this.canvas = canvas;
    this.view = { x: 0, y: 0, k: 1 }; // k = 1 : la texture tient dans le cadre
    this.shapes = [];
    new ResizeObserver(() => this.draw()).observe(canvas);
    canvas.addEventListener('wheel', e => {
      e.preventDefault();
      const [u, v] = this.at(e), k = this.view.k;
      this.view.k = Math.min(40, Math.max(1, k * Math.pow(1.0015, -e.deltaY * (e.deltaMode === 1 ? 33 : 1))));
      // Le point sous la souris reste en place.
      this.view.x += (u - 0.5 - this.view.x) * (1 - k / this.view.k);
      this.view.y += (v - 0.5 - this.view.y) * (1 - k / this.view.k);
      this.draw();
    }, { passive: false });
    let drag = null, down = null;
    canvas.addEventListener('pointerdown', e => { drag = down = [e.clientX, e.clientY]; canvas.setPointerCapture(e.pointerId); });
    canvas.addEventListener('pointerup', e => {
      if (drag && this.image && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 4) onClick(this.at(e));
      drag = null;
    });
    canvas.addEventListener('pointercancel', () => { drag = null; });
    canvas.addEventListener('pointermove', e => {
      if (drag) {
        const s = this.scale() / devicePixelRatio;
        this.view.x -= (e.clientX - drag[0]) / (s * this.w); this.view.y -= (e.clientY - drag[1]) / (s * this.h);
        drag = [e.clientX, e.clientY];
        this.draw();
      } else if (this.image) onHover(this.at(e));
    });
    canvas.addEventListener('pointerleave', () => onHover(null));
  }

  get w() { return this.image?.width || 1; }
  get h() { return this.image?.height || 1; }
  /** Pixels d'écran par pixel de texture. */
  scale() { return Math.min(this.canvas.width / this.w, this.canvas.height / this.h) * this.view.k; }

  at(e) {
    const b = this.canvas.getBoundingClientRect(), s = this.scale() / devicePixelRatio;
    return [(e.clientX - b.left - b.width / 2) / (s * this.w) + 0.5 + this.view.x, (e.clientY - b.top - b.height / 2) / (s * this.h) + 0.5 + this.view.y];
  }

  setImage(image, reset) {
    this.image = image;
    if (reset) this.view = { x: 0, y: 0, k: 1 };
    this.draw();
  }

  /** `shapes` : { uv: [u0, v0, u1, v1, u2, v2, …], strong } ; center : amène le premier triangle dans le cadre s'il en est sorti. */
  show(shapes, center) {
    this.shapes = shapes.map(s => ({ ...s, path: path(s.uv) }));
    const t = shapes.find(s => s.strong)?.uv;
    if (center && t && this.view.k > 1) {
      const s = this.scale(), u = (t[0] + t[2] + t[4]) / 3, v = (t[1] + t[3] + t[5]) / 3;
      const mx = this.canvas.width / (s * this.w) * 0.45, my = this.canvas.height / (s * this.h) * 0.45;
      if (Math.abs(u - 0.5 - this.view.x) > mx) this.view.x = u - 0.5;
      if (Math.abs(v - 0.5 - this.view.y) > my) this.view.y = v - 0.5;
    }
    this.draw();
  }

  draw() {
    if (this.queued) return;
    this.queued = true;
    requestAnimationFrame(() => {
      this.queued = false;
      const c = this.canvas, x = c.getContext('2d'), W = Math.round(c.clientWidth * devicePixelRatio), H = Math.round(c.clientHeight * devicePixelRatio);
      if (!W || !H) return;
      if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
      x.setTransform(1, 0, 0, 1, 0, 0);
      x.clearRect(0, 0, W, H);
      if (!this.image) return;
      const s = this.scale(), sx = s * this.w, sy = s * this.h;
      x.setTransform(sx, 0, 0, sy, W / 2 - (0.5 + this.view.x) * sx, H / 2 - (0.5 + this.view.y) * sy);
      x.imageSmoothingEnabled = s < 3;
      x.drawImage(this.image, 0, 0, 1, 1);
      for (const q of this.shapes) {
        x.fillStyle = q.strong ? '#ff8a1fd0' : '#ffd24a4d';
        x.fill(q.path);
        if (!q.strong) continue;
        // Contour tracé en pixels : il reste visible même sur un triangle minuscule.
        x.save();
        x.resetTransform();
        x.lineWidth = 2 * devicePixelRatio; x.lineJoin = 'round'; x.strokeStyle = '#fff';
        x.beginPath();
        for (let i = 0; i < q.uv.length; i += 6) for (let j = 0; j < 4; j++) {
          const n = i + j % 3 * 2;
          x[j ? 'lineTo' : 'moveTo'](W / 2 + (q.uv[n] - 0.5 - this.view.x) * sx, H / 2 + (q.uv[n + 1] - 0.5 - this.view.y) * sy);
        }
        x.stroke();
        x.restore();
      }
    });
  }
}

function path(uv) {
  const p = new Path2D();
  for (let i = 0; i < uv.length; i += 6) {
    p.moveTo(uv[i], uv[i + 1]); p.lineTo(uv[i + 2], uv[i + 3]); p.lineTo(uv[i + 4], uv[i + 5]); p.closePath();
  }
  return p;
}
