/* 3D pohľad na zapojenie. Čisté WebGL2, bez knižníc a bez sťahovania čohokoľvek zo siete.
   Predmety kreslí karta, názvy a tlačidlá sú obyčajné HTML nad nimi, takže fungujú aj z klávesnice.
   Vo Windows ho volá index.html, v mobile assets/space.html: Space.sync(stav, riadky, farby), Space.show(zapnúť), Space.wake(). */
const Space = (() => {
  "use strict";
  const FOV = 0.56, GATE = [0, 1.2, 0], TAU = Math.PI * 2, HOME = { yaw: 0, pitch: 0.58, zoom: 1 };
  const media = matchMedia("(prefers-reduced-motion: reduce)"), still = { force: null, get matches() { return this.force ?? media.matches; } };      // vypnuté animácie vo Windows; force nastavujú testy
  const byId = (id) => document.getElementById(id);

  /* ---------- matematika ---------- */
  const mix = (a, b, k) => a + (b - a) * k, mix3 = (a, b, k) => [mix(a[0], b[0], k), mix(a[1], b[1], k), mix(a[2], b[2], k)];
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]], dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const norm = (a) => { const l = Math.hypot(...a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
  function mul(a, b) { const o = new Float32Array(16); for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) o[c * 4 + r] = a[r] * b[c * 4] + a[r + 4] * b[c * 4 + 1] + a[r + 8] * b[c * 4 + 2] + a[r + 12] * b[c * 4 + 3]; return o; }
  function perspective(fov, aspect, n, f) { const k = 1 / Math.tan(fov / 2); return new Float32Array([k / aspect, 0, 0, 0, 0, k, 0, 0, 0, 0, (f + n) / (n - f), -1, 0, 0, 2 * f * n / (n - f), 0]); }
  function lookAt(eye, at) { const z = norm(sub(eye, at)), x = norm(cross([0, 1, 0], z)), y = cross(z, x); return new Float32Array([x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0, -dot(x, eye), -dot(y, eye), -dot(z, eye), 1]); }
  // posun, otočenie okolo zvislej a potom vodorovnej osi, zväčšenie
  function place(p, ry = 0, rx = 0, s = 1) { const c = Math.cos(ry), n = Math.sin(ry), d = Math.cos(rx), m = Math.sin(rx); return new Float32Array([c * s, 0, -n * s, 0, n * m * s, d * s, c * m * s, 0, n * d * s, -m * s, c * d * s, 0, p[0], p[1], p[2], 1]); }
  const move = (m, x, y, z, rx = 0) => mul(m, place([x, y, z], 0, rx));
  const bez = (c, t) => { const u = 1 - t, a = u * u * u, b = 3 * u * u * t, d = 3 * u * t * t, e = t * t * t; return [0, 1, 2].map((i) => a * c[0][i] + b * c[1][i] + d * c[2][i] + e * c[3][i]); };
  const spring = (x) => (x >= 1 ? 1 : 1 - Math.pow(1 - x, 3) * (1 - 1.9 * x));            // dobehne s malým prekmitom
  const rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);

  /* ---------- tvary ---------- */
  // obrys so zaoblenými rohmi: [x, y, polomer]
  function outline(pts) {
    const out = [], n = pts.length;
    pts.forEach(([x, y, r = 0], i) => {
      const a = pts[(i + n - 1) % n], b = pts[(i + 1) % n]; if (!r) return out.push([x, y]);
      const to = (q) => { const dx = q[0] - x, dy = q[1] - y, l = Math.hypot(dx, dy); return [x + dx / l * r, y + dy / l * r]; }, p = to(a), q = to(b), steps = r > 0.1 ? 9 : 4;
      for (let k = 0; k <= steps; k++) { const t = k / steps, u = 1 - t, w = 1.2; const d = u * u + w * u * t + t * t; out.push([(u * u * p[0] + w * u * t * x + t * t * q[0]) / d, (u * u * p[1] + w * u * t * y + t * t * q[1]) / d]); }
    });
    const area = out.reduce((s, p, i) => { const q = out[(i + 1) % out.length]; return s + p[0] * q[1] - q[0] * p[1]; }, 0);
    return area < 0 ? out.reverse() : out;
  }
  const rect = (w, h, r) => outline([[-w / 2, -h / 2, r], [w / 2, -h / 2, r], [w / 2, h / 2, r], [-w / 2, h / 2, r]]);
  function triangles(p) {                    // odrezávanie uší, obrysy majú najviac pár desiatok bodov
    const idx = p.map((_, i) => i), out = [], side = (a, b, c) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
    for (let guard = 0; idx.length > 3 && guard < 5000; guard++) {
      let cut = -1;
      for (let i = 0; i < idx.length && cut < 0; i++) {
        const a = p[idx[(i + idx.length - 1) % idx.length]], b = p[idx[i]], c = p[idx[(i + 1) % idx.length]];
        if (side(a, b, c) <= 1e-9) continue;
        if (!idx.some((k) => { const q = p[k]; return q !== a && q !== b && q !== c && side(a, b, q) >= 0 && side(b, c, q) >= 0 && side(c, a, q) >= 0; })) cut = i;
      }
      if (cut < 0) cut = 0;
      out.push(idx[(cut + idx.length - 1) % idx.length], idx[cut], idx[(cut + 1) % idx.length]); idx.splice(cut, 1);
    }
    return [...out, ...idx];
  }
  function extrude(p, depth, bevel) {
    const n = p.length, v = [], edge = p.map((a, i) => { const b = p[(i + 1) % n], l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1; return [(b[1] - a[1]) / l, -(b[0] - a[0]) / l]; });
    const corner = p.map((_, i) => { const a = edge[(i + n - 1) % n], b = edge[i], m = [a[0] + b[0], a[1] + b[1]], l = Math.hypot(...m) || 1, c = (a[0] * b[0] + a[1] * b[1] + 1) / 2; return { dir: [m[0] / l, m[1] / l], grow: 1 / Math.max(0.6, Math.sqrt(c)), soft: a[0] * b[0] + a[1] * b[1] > 0.75 }; });
    const K = 3, rings = [];                 // zaoblená hrana spredu aj zozadu
    for (let k = K; k >= 0; k--) { const a = k / K * Math.PI / 2; rings.push([bevel * (1 - Math.cos(a)), -(depth / 2 - bevel) - bevel * Math.sin(a), Math.cos(a), -Math.sin(a)]); }
    for (let k = 0; k <= K; k++) { const a = k / K * Math.PI / 2; rings.push([bevel * (1 - Math.cos(a)), depth / 2 - bevel + bevel * Math.sin(a), Math.cos(a), Math.sin(a)]); }
    const at = (i, r) => { const c = corner[i], d = r[0] * c.grow; return [p[i][0] - c.dir[0] * d, p[i][1] - c.dir[1] * d, r[1]]; };
    const push = (i, e, r) => { const d = corner[i].soft ? corner[i].dir : edge[e]; v.push(...at(i, r), d[0] * r[2], d[1] * r[2], r[3]); };
    for (let k = 0; k + 1 < rings.length; k++) for (let i = 0; i < n; i++) { const j = (i + 1) % n, a = rings[k], b = rings[k + 1]; push(i, i, a); push(j, i, a); push(j, i, b); push(i, i, a); push(j, i, b); push(i, i, b); }
    const front = rings[rings.length - 1], back = rings[0], tri = triangles(p.map((_, i) => at(i, front)));
    for (let k = 0; k < tri.length; k += 3) { for (const i of [0, 1, 2]) v.push(...at(tri[k + i], front), 0, 0, 1); for (const i of [2, 1, 0]) v.push(...at(tri[k + i], back), 0, 0, -1); }
    return v;
  }
  function ball(r) { const v = [], A = 12, B = 8, q = (a, b) => { const x = Math.sin(b) * Math.cos(a), y = Math.cos(b), z = Math.sin(b) * Math.sin(a); v.push(x * r, y * r, z * r, x, y, z); };
    for (let i = 0; i < A; i++) for (let j = 0; j < B; j++) { const a = i / A * TAU, c = (i + 1) / A * TAU, b = j / B * Math.PI, d = (j + 1) / B * Math.PI; q(a, b); q(c, d); q(a, d); q(a, b); q(c, b); q(c, d); } return v; }
  const U = 1.29 / 64, logo = (pts) => outline(pts.map(([x, y, r = 1.4]) => [(x - 32) * U, (32 - y) * U, r * U]));       // rovnaké súradnice ako ikona appky
  const SHAPES = {
    tile: () => extrude(rect(2, 2, 0.54), 0.44, 0.07),
    left: () => extrude(logo([[4, 12, 12], [30, 12], [30, 23], [38, 23], [38, 41], [30, 41], [30, 52], [4, 52, 12]]), 0.72, 0.035),
    right: () => extrude(logo([[34, 12], [60, 12, 12], [60, 52, 12], [34, 52], [34, 45], [42, 45], [42, 19], [34, 19]]), 0.72, 0.035),
    folder: () => extrude(outline([[-0.62, 0, 0.08], [0.62, 0, 0.08], [0.62, 0.8, 0.08], [0.02, 0.8, 0.05], [-0.12, 0.94, 0.05], [-0.62, 0.94, 0.08]]), 0.14, 0.03),
    flap: () => extrude(outline([[-0.62, 0, 0.08], [0.62, 0, 0.08], [0.62, 0.66, 0.08], [-0.62, 0.66, 0.08]]), 0.1, 0.03),
    phone: () => extrude(rect(0.64, 1.28, 0.13), 0.1, 0.035), phoneGlass: () => extrude(rect(0.55, 1.18, 0.1), 0.02, 0.006),
    screen: () => extrude(rect(1.5, 0.96, 0.09), 0.1, 0.03), screenGlass: () => extrude(rect(1.38, 0.84, 0.05), 0.02, 0.006),
    neck: () => extrude(rect(0.16, 0.36, 0.02), 0.08, 0.02), foot: () => extrude(rect(0.66, 0.4, 0.1), 0.06, 0.02),
    box: () => extrude(rect(1.1, 0.42, 0.1), 0.7, 0.05), led: () => extrude(rect(0.3, 0.07, 0.03), 0.02, 0.006),
    ball: () => ball(1),
  };

  /* ---------- shadery ---------- */
  const HEAD = "#version 300 es\nprecision highp float;\n";
  const LIGHT = `uniform vec3 uEye,uCol,uA,uB,uGate;uniform float uGlow,uEmit,uAlpha;in vec3 vW,vN;out vec4 o;
    vec3 lit(vec3 c){vec3 N=normalize(vN),V=normalize(uEye-vW),L=normalize(vec3(-.38,.78,.5));if(dot(N,V)<0.)N=-N;
      float d=max(dot(N,L),0.),s=pow(max(dot(N,normalize(L+V)),0.),56.),r=pow(1.-max(dot(N,V),0.),3.);
      vec3 g=uGate-vW;float q=dot(g,g);vec3 G=mix(uA,uB,smoothstep(-.6,.6,vW.x));
      return c*(.34+.2*(N.y*.5+.5)+.58*d)+s*.2+r*.12*mix(vec3(1.),G,.6)+G*uGlow*(max(dot(N,normalize(g)),0.)*.9+.1)*2.2/(1.6+q)*.55+c*uEmit;}`;
  const SRC = {
    solid: [`in vec3 aP,aN;uniform mat4 uM,uVP;out vec3 vW,vN;void main(){vec4 w=uM*vec4(aP,1.);vW=w.xyz;vN=mat3(uM)*aN;gl_Position=uVP*w;}`, `${LIGHT}void main(){vec3 c=lit(uCol);o=vec4(c*uAlpha,uAlpha);}`],
    cable: [`in vec2 aP;uniform mat4 uVP;uniform vec3 uC[4];uniform float uR,uGrow;out vec3 vW,vN;out float vT;
      void main(){float t=aP.x*uGrow,u=1.-t;vec3 p=u*u*u*uC[0]+3.*u*u*t*uC[1]+3.*u*t*t*uC[2]+t*t*t*uC[3];
        vec3 T=normalize(3.*u*u*(uC[1]-uC[0])+6.*u*t*(uC[2]-uC[1])+3.*t*t*(uC[3]-uC[2])+vec3(1e-5)),S=normalize(cross(T,vec3(0.,1.,.001))),Y=cross(S,T);
        vN=cos(aP.y)*S+sin(aP.y)*Y;vW=p+vN*uR;vT=t;gl_Position=uVP*vec4(vW,1.);}`,
      `${LIGHT}in float vT;uniform float uLen,uTime,uFlow,uDash;void main(){float x=vT*uLen;if(uDash>0.&&fract(x*2.2-uTime*1.4)>.5)discard;
        float f=fract(x*.62-uTime);float k=smoothstep(.0,.12,f)*(1.-smoothstep(.12,.5,f))*abs(uFlow);vec3 c=lit(uCol);c=mix(c,mix(uCol,vec3(1.),.72)*1.15,k);o=vec4(c*uAlpha,uAlpha);}`],
    // podlaha z bodov, cez ktorú prechádzajú vlny
    floor: [`uniform mat4 uVP;uniform vec3 uEye,uA,uB;uniform vec4 uS[4];uniform float uTime,uGlow,uPx,uFar;out vec4 vC;const int N=74;
      void main(){vec2 g=(vec2(gl_VertexID%N,gl_VertexID/N)-float(N-1)*.5)*.46;float d=length(g);
        float v=pow(max(0.,sin(d*2.1-uTime*1.5)),3.)*max(0.,1.-d/uFar)*uGlow*.5;
        for(int i=0;i<4;i++){float e=length(g-uS[i].xy)-uS[i].z;v+=exp(-e*e*3.)*uS[i].w;}
        vec4 p=uVP*vec4(g.x,v*.2,g.y,1.);gl_Position=p;gl_PointSize=max(1.5,uPx*(.046+.04*min(v,1.4))/p.w*1000.);
        float a=(.26+.74*min(v,1.))*pow(max(0.,1.-d/uFar),1.3);vec3 c=mix(vec3(1.),mix(uA,uB,smoothstep(-1.,1.,g.x))*1.25,clamp(v*1.6,0.,.92)*step(.02,uGlow+v));vC=vec4(c*a,a);}`,
      `in vec4 vC;out vec4 o;void main(){float r=length(gl_PointCoord-.5);float k=1.-smoothstep(.34,.5,r);if(k<=0.)discard;o=vC*k;}`],
    // škvrny na podlahe: tieň, žiara a krúžok s priebehom
    decal: [`uniform mat4 uVP;uniform vec4 uAt;out vec2 vU;void main(){vec2 q=vec2(gl_VertexID%2,gl_VertexID/2)*2.-1.;vU=q;gl_Position=uVP*vec4(uAt.x+q.x*uAt.w,uAt.y,uAt.z+q.y*uAt.w,1.);}`,
      `in vec2 vU;out vec4 o;uniform int uMode;uniform vec3 uCol;uniform float uAlpha,uP;void main(){float r=length(vU);
        if(uMode==0){float a=pow(max(0.,1.-r),1.6)*uAlpha;o=vec4(0.,0.,0.,a);}
        else if(uMode==1){float a=pow(max(0.,1.-r),2.)*uAlpha;o=vec4(uCol*a,0.);}
        else{float w=fwidth(r),b=smoothstep(.80-w,.80+w,r)*(1.-smoothstep(.95-w,.95+w,r));float t=atan(vU.x,-vU.y)/6.2831853+.5;t=fract(t+.5);
          float on=step(t,uP);vec3 c=mix(vec3(1.),uCol,on);float a=b*mix(.13,1.,on)*uAlpha;o=vec4(c*a,a);}}`],
    spark: [`in vec3 aP;in float aS;in vec4 aC;uniform mat4 uVP;uniform float uPx;out vec4 vC;void main(){gl_Position=uVP*vec4(aP,1.);gl_PointSize=uPx*aS/gl_Position.w*1000.;vC=aC;}`,
      `in vec4 vC;out vec4 o;void main(){float r=length(gl_PointCoord-.5)*2.;float a=pow(max(0.,1.-r),2.2)+.9*(1.-smoothstep(.12,.24,r));o=vec4(vC.rgb*a*vC.a,0.);}`],
  };

  let gl = null, cv = null, stage = null, tags = null, P = {}, M = {}, cableVao, cableCount, emptyVao, sparkVao, sparkBuf, broken = false;
  function program([vs, fs]) {
    const p = gl.createProgram(), add = (type, src) => { const s = gl.createShader(type); gl.shaderSource(s, HEAD + src); gl.compileShader(s); if (!gl.getShaderParameter(s, gl.COMPILE_STATUS) && !gl.isContextLost()) throw new Error(gl.getShaderInfoLog(s)); gl.attachShader(p, s); };
    add(gl.VERTEX_SHADER, vs); add(gl.FRAGMENT_SHADER, fs); gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS) && !gl.isContextLost()) throw new Error(gl.getProgramInfoLog(p));
    const u = {}; for (let i = 0; i < gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i++) { const n = gl.getActiveUniform(p, i).name.replace("[0]", ""); u[n] = gl.getUniformLocation(p, n); }
    return { p, u, a: (n) => gl.getAttribLocation(p, n) };
  }
  function vao(prog, data, parts, usage) {
    const v = gl.createVertexArray(), b = gl.createBuffer(), stride = parts.reduce((s, x) => s + x[1], 0) * 4; let at = 0;
    gl.bindVertexArray(v); gl.bindBuffer(gl.ARRAY_BUFFER, b); if (data) gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(data), usage || gl.STATIC_DRAW);
    for (const [name, n] of parts) { const l = prog.a(name); if (l >= 0) { gl.enableVertexAttribArray(l); gl.vertexAttribPointer(l, n, gl.FLOAT, false, stride, at); } at += n * 4; }
    gl.bindVertexArray(null); return [v, b];
  }
  function build() {
    for (const k in SRC) P[k] = program(SRC[k]);
    for (const k in SHAPES) { const d = SHAPES[k](); M[k] = { v: vao(P.solid, d, [["aP", 3], ["aN", 3]])[0], n: d.length / 6 }; }
    const c = [], S = 56, R = 10; for (let i = 0; i < S; i++) for (let j = 0; j < R; j++) { const a = i / S, b = (i + 1) / S, d = j / R * TAU, e = (j + 1) / R * TAU; c.push(a, d, b, d, b, e, a, d, b, e, a, e); }
    cableVao = vao(P.cable, c, [["aP", 2]])[0]; cableCount = c.length / 2;
    [sparkVao, sparkBuf] = vao(P.spark, null, [["aP", 3], ["aS", 1], ["aC", 4]]); emptyVao = gl.createVertexArray();
  }
  function init() {
    if (gl || broken) return !broken;
    cv = byId("gl"); stage = byId("stage"); tags = byId("tags");
    try {
      gl = cv.getContext("webgl2", { alpha: true, antialias: true, powerPreference: "low-power" });
      if (!gl) throw new Error("webgl2");
      build();
    } catch (e) { console.warn("3D", e); broken = true; gl = null; return false; }
    cv.addEventListener("webglcontextlost", (e) => { e.preventDefault(); lost = true; });
    cv.addEventListener("webglcontextrestored", () => { lost = false; try { build(); wake(); } catch (e) { console.warn("3D", e); } });
    listen(); new ResizeObserver(() => wake()).observe(stage);
    return true;
  }

  /* ---------- scéna ---------- */
  const nodes = new Map(), glows = []; let shocks = [], sparks = [], col = null;
  const cam = { ...HOME, yawTo: 0, pitchTo: HOME.pitch, zoomTo: 1, far: 0, farTo: 15, z: 0, zTo: 0, intro: 1 };
  let on = false, live = false, armed = false, gate = 0, gateWait = 0, power = 0, lift = 0, raf = 0, last = 0, t = 0, lost = false, fresh = true, busyUntil = 0, hover = null, drag = null, view = null, first = true, outer = 6, tall = false, wide = 0.85 /* od akého pomeru strán stoja predmety po stranách */, fitted = {}, args = null, pinch = null;
  const TOPS = { folder: 0.96, phone: 1.32, screen: 1.46, box: 0.45 }, home = () => (tall ? 0.78 : HOME.pitch), touch = matchMedia("(hover: none)");

  const WIDE = { folder: 0.82, phone: 0.56, screen: 0.94, box: 0.74 };
  // Displej na výšku: priečinky stoja v radoch za konektorom, zariadenia pred ním.
  function rowsOf(list, side) {
    const n = list.length, cap = n === 4 ? 2 : n <= 6 ? 3 : n <= 12 ? 4 : n <= 20 ? 5 : 7, s = cap <= 3 ? 1 : cap === 4 ? 0.8 : cap === 5 ? 0.64 : 0.48, rows = Math.ceil(n / cap), gap = 7 / Math.max(3, cap);
    list.forEach((d, i) => {
      const row = Math.floor(i / cap), k = Math.min(cap, n - row * cap), x = (i % cap - (k - 1) / 2) * (cap === 2 ? 3.2 : gap), far = side < 0 ? rows - 1 - row : row;
      d.to = [x, 0, side * ((side < 0 ? 4.5 : 3.3) + far * (n === 4 ? 3.1 : 2.5 * s) - x * x * 0.05)]; d.size = s * (d.ghost ? 0.86 : 1); d.slot = [i, n]; d.rows = n > 4 ? rows : 1; d.cols = Math.max(2, cap);
    });
    return 5;
  }
  // Najbližšia kamera, z ktorej je na displeji na výšku vidno všetko aj s menovkami.
  function fit(w, h) {
    const list = [...nodes.values()].filter((n) => !n.gone), key = [w, h, ...list.map((n) => n.to.join() + n.size)].join("|"); if (key === fitted.key) return fitted;
    const cp = Math.cos(home()), sp = Math.sin(home()), f = h / (2 * Math.tan(FOV / 2)), pts = [[1.1, 2.3, 0, 0, 0], [1.1, 0.1, 0.3, 0, 0]];
    for (const n of list) { const a = Math.abs(n.to[0]) + (WIDE[n.shape] + 0.12) * n.size; pts.push([a, TOPS[n.shape] * n.size, n.to[2], n.side < 0 ? n.h || 44 : 0, 0], [a, 0, n.to[2] + 0.4 * n.size, 0, n.side > 0 ? (n.h || 44) + 6 : 0]); }
    fitted = { key, far: 40, z: 0 };
    for (let far = 15; far < 40; far *= 1.03) { const ok = []; for (let z = -4; z <= 4; z += 0.25) if (pts.every(([x, y, q, up, down]) => { const a = y - 0.8, b = q - z, d = far - a * sp - b * cp, v = h / 2 - (a * cp - b * sp) / d * f; return d > 1 && x / d * f < w / 2 - 12 && v - up > 10 && v + down < h - 10; })) ok.push(z); if (ok.length) return Object.assign(fitted, { far, z: ok[ok.length >> 1] }); }
    return fitted;
  }
  // Stĺpec predmetov na jednej strane. Pri väčšom počte sa zmenšia a rozložia do viacerých radov.
  function layout(list, side) {
    if (tall) return rowsOf(list, side);
    const n = list.length, s = n <= 4 ? 1 : n <= 12 ? 0.76 : 0.56, gap = 2.15 * s, cap = Math.floor(6.6 / gap) + 1; let far = 4.5;
    list.forEach((d, i) => {
      const row = Math.floor(i / cap), k = Math.min(cap, n - row * cap), j = i % cap, z = (j - (k - 1) / 2) * gap + (k > 1 ? -0.2 : 0.35) + (row % 2) * gap * 0.35;
      const x = 4.5 + row * 1.75 * s - z * z * 0.075; far = Math.max(far, x);
      d.to = [side * x, 0, z]; d.size = s * (d.ghost ? 0.86 : 1); d.slot = [i, n]; d.rows = Math.ceil(n / cap);
    });
    return far;
  }
  function sync(s, rows, look) {
    if (!gl) return;
    args = [s, rows, look]; wide = s.wide || 0.85; tall = stage.clientWidth < stage.clientHeight * wide;
    col = { read: rgb(look.read), write: rgb(look.write), part: rgb(look.part), bg: rgb(look.bg), plate: rgb(look.plate) };
    const was = live; live = s.status === "on"; armed = !!s.enabled; const reach = live || !!s.reach;      // reach: zariadenia sú dostupné aj bez zapnutého zdieľania (mobil)
    const flowing = new Map(s.devices.filter((d) => d.active && d.share).map((d) => [d.share, d.direction])), kind = (sh) => (sh.mode === "read" ? "read" : "write");
    const left = s.shares.map((sh, i) => { const ok = sh.enabled && sh.exists; return { key: "s" + sh.path, shape: "folder", name: sh.name, link: live && ok, dim: !ok, color: kind(sh), flow: live && ok ? flowing.get(sh.path) : null,
      html: `<b>${esc(sh.name)}</b><span class="${sh.exists ? "" : "bad"}">${!sh.exists ? _("Priečinok sa nenašiel") : sh.enabled ? MODES[sh.mode][0] : _("Vypnutý")}</span>`, act: ["openshare", i] }; });
    const shapeOf = (k) => (k === "android" ? "phone" : k === "windows" ? "screen" : "box");
    const right = rows.map((d) => { const p = s.paired.find((x) => x.fp === d.key), sh = s.shares.find((x) => x.path === d.share);
      return { key: "d" + d.key, shape: d.fast ? shapeOf(p?.kind) : "box", name: d.name, link: reach && d.online, dim: !d.online, color: d.mine ? (d.mine.direction === "up" ? "write" : "read") : sh ? kind(sh) : "read", flow: reach && d.active ? d.direction : null,
        pct: d.active ? (d.mine ? percent(d.mine) : d.percent) : null, html: `<b>${esc(d.name)}</b><span class="${d.broken && !d.active ? "bad" : ""}">${esc(doing(d))}</span>`, act: d.fast ? ["peer", d.key] : null }; });
    const pr = s.pairing && ["connecting", "compare", "waiting"].includes(s.pairing.state) ? s.pairing : null; let beam = null;
    if (reach) for (const d of s.nearby) { const n = { key: "n" + d.id, shape: shapeOf(d.kind), name: d.name, ghost: true, color: "read", html: T`<b>${esc(d.name)}</b><i>Prepojiť</i>`, act: ["pair", d.id], label: T`Prepojiť so zariadením ${d.name}` }; if (pr && !beam && d.name === pr.name) beam = n; right.push(n); }
    if (pr && !beam && reach) right.push(beam = { key: "p", shape: shapeOf(pr.kind), name: pr.name, ghost: true, color: "read", html: T`<b>${esc(pr.name)}</b><span>Prepája sa</span>`, act: null });
    if (beam) beam.beam = true;
    // vzadu tie, čo tu nie sú, potom nájdené a vpredu pripojené
    const back = (d) => (d.dim ? 0 : d.ghost ? 1 : 2); outer = Math.max(layout(left, -1), layout([...right].sort((a, b) => back(a) - back(b)), 1));

    const seen = new Set();
    for (const [side, list] of [[-1, left], [1, right]]) list.forEach((d, i) => {
      seen.add(d.key); let n = nodes.get(d.key);
      if (!n) {
        n = { ...d, side, pos: d.to.slice(), s: d.size, in: 0, link: 0, flowOn: 0, beamOn: 0, wait: first ? 0.12 * i : 0, plug: 0, up: 0, phase: i * 0.37 };
        const ghost = d.ghost ? null : [...nodes.values()].find((g) => g.ghost && !g.gone && g.name === d.name);           // práve prepojené zariadenie ostane, kde stálo
        if (ghost) { n.pos = ghost.pos.slice(); n.in = ghost.in; n.beamOn = 0; drop(ghost); }
        n.tag = document.createElement(d.act ? "button" : "div"); n.tag.className = "tag"; nodes.set(d.key, n); tags.append(n.tag);
      }
      const { link, ...rest } = d; Object.assign(n, rest, { linked: !!link, beam: !!d.beam, pct: d.pct ?? null, flow: d.flow || null, gone: false, side });
      if (n.tag._html !== d.html) { n.tag._html = d.html; n.tag.innerHTML = d.html; n.w = 0; }
      if (d.act) { const [k, v] = d.act; for (const a of ["openshare", "peer", "pair"]) if (a !== k) delete n.tag.dataset[a]; n.tag.dataset[k] = v; n.tag.dataset.key = "x" + d.key; if (d.label) n.tag.setAttribute("aria-label", d.label); }
      if (tags.children[side < 0 ? i : left.length + i] !== n.tag && document.activeElement !== n.tag) tags.insertBefore(n.tag, tags.children[side < 0 ? i : left.length + i] || null);      // poradie pre klávesnicu
    });
    for (const n of nodes.values()) if (!seen.has(n.key)) { n.gone = true; n.linked = false; n.beam = false; n.flow = null; }

    if (live && (!was || first)) {           // zapnutie: káble priečinkov, zacvaknutie, potom zariadenia
      gateWait = first ? 0.75 : 0.42; for (const n of nodes.values()) if (n.linked) { n.link = 0; n.plug = 0; n.wait = (n.side < 0 ? 0.05 : 0.85) + (first ? 0.35 : 0) + n.phase * 0.12; }
    }
    first = false; stir(1600); wake();
  }
  function drop(n) { n.tag.remove(); nodes.delete(n.key); if (hover === n) hover = null; }
  const shock = (x, z, amp) => { shocks.push({ x, z, r: 0.2, amp }); if (shocks.length > 4) shocks.shift(); };
  function burst(p, c, n, v) { if (!still.matches) for (let i = 0; i < n; i++) { const a = Math.random() * TAU, u = 0.35 + Math.random(), y = 0.5 + Math.random() * 1.4; sparks.push({ p: p.slice(), v: [Math.cos(a) * u * v, y * v, Math.sin(a) * u * v], life: 1, k: 1.1 + Math.random() * 1.2, c: Math.random() < 0.35 ? [1, 1, 1] : c }); } if (sparks.length > 400) sparks.splice(0, sparks.length - 400); }
  function curveOf(n) {
    if (tall) {
      const [x, , z] = n.pos, o = clamp(x * 0.17, -0.62, 0.62);
      if (n.side < 0) { const e = [x, 0.3 * n.s, z + 0.3 * n.s], g = [o, GATE[1] + 0.94, 0]; return [e, [x, 0.12, z + 1.5], [o, g[1] + 0.95, -0.7], g]; }
      const e = [x, TOPS[n.shape] * n.s, z], g = [o, GATE[1] - 0.94, 0.05]; return [g, [o, 0.1, Math.max(1.2, z * 0.62)], [x, e[1] + 0.8 * n.s, z - 0.7], e];
    }
    const [i, k] = n.slot, o = k < 2 ? 0 : (i / (k - 1) - 0.5) * Math.min(0.9, (k - 1) * 0.28), q = n.side, near = [q * 0.96, GATE[1] - o, 0], [x, , z] = n.pos, h = 0.42 * n.s, end = [x - q * 0.5 * n.s, h, z];
    const a = [near[0] + q * 1.5, near[1], 0], b = [end[0] - q * 1.7, 0.16, z];
    return q < 0 ? [end, b, a, near] : [near, a, b, end];
  }

  /* ---------- krok a kreslenie ---------- */
  function step(dt) {
    const jump = still.matches, k = jump ? 1 : 1 - Math.exp(-dt * 7), go = (v, to, rate) => (jump ? to : v < to ? Math.min(to, v + dt * rate) : Math.max(to, v - dt * rate));
    if (gateWait > 0 && !jump) gateWait -= dt; const shut = live && (gateWait <= 0 || jump), before = gate;
    gate = go(gate, shut ? 1 : 0, shut ? 5 : 3.2);
    if (shut && before < 1 && gate === 1) { shock(0, 0, 1.25); burst([0, GATE[1], 0.36], col.read, 22, 1.7); burst([0, GATE[1], 0.36], col.write, 22, 1.7); stir(1500); }
    power += ((live ? gate : 0) - power) * (jump ? 1 : 1 - Math.exp(-dt * 4)); lift += ((!touch.matches && byId("gate").matches(":hover") ? 1 : 0) - lift) * k;
    for (const n of [...nodes.values()]) {
      if (jump) n.wait = 0;                  // bez animácií sa na nič nečaká
      if (n.wait > 0 && !n.gone) { n.wait -= dt; if (n.in === 0) continue; }
      n.in = go(n.in, n.gone ? 0 : 1, n.gone ? 3.5 : 2.1); if (n.gone && n.in <= 0) { drop(n); continue; }
      n.pos = mix3(n.pos, n.to, k * 0.7); n.s = mix(n.s, n.size, k); n.up = mix(n.up, hover === n || document.activeElement === n.tag ? 1 : 0, k);
      const want = n.linked && !(n.wait > 0) ? 1 : 0, old = n.link; n.link = go(n.link, want, want ? 1.9 : 3);
      if (want && old < 1 && n.link === 1 && n.side > 0 && !jump) { n.plug = 1; shock(n.pos[0], n.pos[2], 0.75); burst(curveOf(n)[3], col[n.color], 16, 1.1); }
      n.plug = Math.max(0, n.plug - dt * 1.8); n.flowOn = go(n.flowOn, n.flow ? 1 : 0, 3); n.beamOn = go(n.beamOn, n.beam ? 1 : 0, 1.6); if (n.flow) n.dir = n.flow === "up" ? -1 : 1;
    }
    for (const s of shocks) { s.r += dt * 6.2; s.amp *= Math.exp(-dt * 1.7); } shocks = shocks.filter((s) => s.amp > 0.03);
    for (const p of sparks) { p.life -= dt * p.k; p.v[1] -= dt * 4.2; for (let i = 0; i < 3; i++) p.p[i] += p.v[i] * dt; if (p.p[1] < 0.03) { p.p[1] = 0.03; p.v[1] *= -0.35; } } sparks = sparks.filter((p) => p.life > 0);
    if (drag === null) cam.yaw += (cam.yawTo - cam.yaw) * k; else cam.yaw = cam.yawTo;
    cam.pitch += (cam.pitchTo - cam.pitch) * k; cam.zoom += (cam.zoomTo - cam.zoom) * k; cam.far = cam.far ? mix(cam.far, cam.farTo, k * 0.5) : cam.farTo; cam.z += (cam.zTo - cam.z) * k * 0.5; cam.intro = jump ? 0 : cam.intro * Math.exp(-dt * 2.4);
  }
  const screen = (p) => { const m = view.vp, w = m[3] * p[0] + m[7] * p[1] + m[11] * p[2] + m[15]; return [(m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12]) / w * view.w / 2 + view.w / 2, view.h / 2 - (m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13]) / w * view.h / 2, w]; };
  function solid(name, m, c, { emit = 0, alpha = 1 } = {}) { const { u } = P.solid; gl.uniformMatrix4fv(u.uM, false, m); gl.uniform3fv(u.uCol, c); gl.uniform1f(u.uEmit, emit); gl.uniform1f(u.uAlpha, alpha); gl.bindVertexArray(M[name].v); gl.drawArrays(gl.TRIANGLES, 0, M[name].n); }
  const LIFTS = { phone: 0.68, screen: 0.86, box: 0.24, folder: 0 };
  function item(n) {
    const s = n.s * spring(clamp(n.in, 0, 1)), a = n.ghost ? 0.42 + 0.2 * n.up + 0.14 * n.beamOn * (1 + Math.sin(t * 5)) : 1, o = { alpha: a };
    const float = n.ghost && !still.matches ? 0.06 + 0.05 * Math.sin(t * 1.6 + n.phase * 9) : 0, y = 0.1 * n.up + float + 0.14 * n.plug * Math.sin(n.plug * Math.PI);
    const body = n.dim ? col.part : mix3(col.part, [1, 1, 1], 0.1), tint = n.dim ? mix3(col.part, [1, 1, 1], 0.1) : col[n.color], hot = n.dim ? 0 : 0.04 + 0.12 * n.link + 0.14 * n.flowOn * (0.5 + 0.5 * Math.sin(t * 6)) + 0.5 * n.plug;
    const root = place([n.pos[0], y + LIFTS[n.shape] * s, n.pos[2]], cam.yaw * 0.72 - (tall ? n.pos[0] * 0.09 : n.side * 0.34), 0, s);
    if (n.shape === "folder") { solid("folder", root, mix3(tint, [0, 0, 0], 0.28), o); solid("flap", mul(root, place([0, 0.01, 0.1], 0, 0.2 + 0.16 * n.up)), tint, { ...o, emit: hot * 0.45 }); }
    else if (n.shape === "phone") { const m = move(root, 0, 0, 0, -0.14); solid("phone", m, body, o); solid("phoneGlass", move(m, 0, 0, 0.052), tint, { ...o, emit: hot }); }
    else if (n.shape === "screen") { const m = move(root, 0, 0.12, 0, -0.06); solid("foot", move(root, 0, -0.82, 0, -Math.PI / 2), body, o); solid("neck", move(root, 0, -0.62, -0.05), body, o); solid("screen", m, body, o); solid("screenGlass", move(m, 0, 0, 0.052), tint, { ...o, emit: hot }); }
    else { solid("box", root, body, o); solid("led", move(root, -0.28, -0.04, 0.352), tint, { ...o, emit: hot * 2 }); }
  }
  function cable(n, c, grow, { dash = 0, alpha = 1, r = 0.055 } = {}) {
    const { u } = P.cable, len = c.slice(1).reduce((a, p, i) => a + Math.hypot(...sub(p, c[i])), 0) * 0.92;
    gl.uniform3fv(u.uC, c.flat()); gl.uniform1f(u.uGrow, grow); gl.uniform1f(u.uR, r * Math.sqrt(n.s)); gl.uniform1f(u.uLen, len); gl.uniform1f(u.uTime, still.matches ? 0.3 : t * 1.05 * (n.dir || 1)); gl.uniform1f(u.uFlow, n.flowOn); gl.uniform1f(u.uDash, dash);
    gl.uniform3fv(u.uCol, live || n.flow ? col[n.color] : mix3(col.bg, [1, 1, 1], 0.2)); gl.uniform1f(u.uEmit, 0.1 + 0.18 * power); gl.uniform1f(u.uAlpha, alpha); gl.bindVertexArray(cableVao); gl.drawArrays(gl.TRIANGLES, 0, cableCount);
    const shine = [1, 1, 1].map((w, i) => mix(col[n.color][i], w, 0.35));
    if (n.flowOn > 0.02 && !still.matches) for (let i = 0; i < 7; i++) { let f = ((i / 7 + t * 0.26 * (n.dir || 1)) % 1 + 1) % 1; glows.push([...bez(c, f * grow), 0.3, ...shine, 0.5 * n.flowOn * Math.sin(f * Math.PI) ** 0.5]); }
    if (grow > 0.01 && grow < 0.995) glows.push([...bez(c, grow), 0.62, ...shine, 0.95]);
  }
  function common(p) { const { u } = P[p]; gl.useProgram(P[p].p); gl.uniformMatrix4fv(u.uVP, false, view.vp); if (u.uEye) gl.uniform3fv(u.uEye, view.eye); if (u.uA) gl.uniform3fv(u.uA, col.read); if (u.uB) gl.uniform3fv(u.uB, col.write); if (u.uGate) gl.uniform3fv(u.uGate, GATE); if (u.uGlow) gl.uniform1f(u.uGlow, power); if (u.uPx) gl.uniform1f(u.uPx, view.h * view.q / (2 * Math.tan(FOV / 2)) / 1000); return u; }
  function decal(u, mode, x, z, size, c, alpha, p = 0) { gl.uniform1i(u.uMode, mode); gl.uniform4f(u.uAt, x, mode === 2 ? 0.012 : 0.004, z, size); gl.uniform3fv(u.uCol, c); gl.uniform1f(u.uAlpha, alpha); gl.uniform1f(u.uP, p); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4); }

  function draw() {
    const w = stage.clientWidth, h = stage.clientHeight, q = Math.min(2, devicePixelRatio || 1); if (!w || !h) return;
    if (cv.width !== Math.round(w * q) || cv.height !== Math.round(h * q)) { cv.width = Math.round(w * q); cv.height = Math.round(h * q); }
    const tan = Math.tan(FOV / 2), aspect = w / h; if (tall !== w < h * wide && args) sync(...args);
    if (tall) { const v = fit(w, h); cam.farTo = v.far * (1 + 0.45 * Math.sin(cam.yaw) ** 2); cam.zTo = v.z; if (fresh) { cam.z = v.z; cam.far = cam.farTo; } } else { cam.zTo = 0; cam.farTo = Math.max((outer + 0.75) / (1 - Math.min(0.42, 350 / w)) / (tan * aspect), 8.4 / (2 * tan)); } fresh = false;
    const sway = still.matches || drag ? 0 : 0.07 * Math.sin(t * 0.21), yaw = cam.yaw + sway - cam.intro * 0.55, pitch = Math.min(1.35, cam.pitch + cam.intro * 0.45), far = cam.far / cam.zoom * (1 + cam.intro * 0.4);
    const at = [0, 0.8, cam.z], eye = [at[0] + far * Math.sin(yaw) * Math.cos(pitch), at[1] + far * Math.sin(pitch), at[2] + far * Math.cos(yaw) * Math.cos(pitch)];
    view = { w, h, q, eye, yaw, vp: mul(perspective(FOV, aspect, 0.5, 140), lookAt(eye, at)) }; glows.length = 0;
    const list = [...nodes.values()].filter((n) => n.in > 0);
    gl.viewport(0, 0, cv.width, cv.height); gl.clearColor(0, 0, 0, 0); gl.depthMask(true); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT); gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);

    gl.disable(gl.DEPTH_TEST); let u = common("decal"); gl.bindVertexArray(emptyVao);
    decal(u, 1, -1.1, 0.2, 4.6, col.read, 0.34 * power); decal(u, 1, 1.1, 0.2, 4.6, col.write, 0.34 * power); decal(u, 0, 0, 0, 1.9, [0, 0, 0], 0.5);
    for (const n of list) { const k = clamp(n.in, 0, 1); decal(u, 0, n.pos[0], n.pos[2], 1.05 * n.s, [0, 0, 0], (n.ghost ? 0.18 : 0.46) * k); if (n.linked || n.beam) decal(u, 1, n.pos[0], n.pos[2], 1.7 * n.s, col[n.color], k * (0.12 * n.link + 0.22 * n.flowOn + 0.4 * n.plug + 0.2 * n.beamOn)); }
    u = common("floor"); gl.uniform1f(u.uTime, still.matches ? 0 : t); gl.uniform1f(u.uFar, 9 + outer); gl.uniform4fv(u.uS, [0, 1, 2, 3].flatMap((i) => { const s = shocks[i]; return s ? [s.x, s.z, s.r, s.amp] : [0, 0, 0, 0]; })); gl.drawArrays(gl.POINTS, 0, 74 * 74);
    u = common("decal"); for (const n of list) if (n.flowOn > 0.02 || n.beamOn > 0.02) decal(u, 2, n.pos[0], n.pos[2], 1.12 * n.s, col[n.color], Math.max(n.flowOn, n.beamOn), n.beamOn > 0.02 ? 0.25 : n.pct == null ? 0 : n.pct / 100);

    gl.enable(gl.DEPTH_TEST); common("solid");
    const base = place([GATE[0], GATE[1] + 0.05 * lift, 0], 0, 0, 1 + 0.03 * lift + 0.035 * Math.sin(gate * Math.PI)), grey = [0.52, 0.53, 0.555], lit = live || armed ? 1 : 0;
    solid("tile", base, mix3(mix3(col.bg, [0, 0, 0], 0.32), col.plate, power));
    solid("left", move(base, -(1 - gate) * 5 * U, 0, 0), lit ? col.read : grey, { emit: 0.16 * power }); solid("right", move(base, (1 - gate) * 9 * U, 0, 0), lit ? col.write : grey, { emit: 0.16 * power });
    for (const n of list) if (!n.ghost) item(n);
    common("cable");
    for (const n of list) { n.curve = curveOf(n); if (n.link > 0.005) cable(n, n.curve, 1 - Math.pow(1 - n.link, 2)); }
    common("solid"); for (const n of list) if (n.link > 0.03) { const g = 1 - Math.pow(1 - n.link, 2), e = bez(n.curve, g); solid("ball", place(e, 0, 0, (0.1 + 0.07 * n.plug) * Math.sqrt(n.s)), mix3(col.plate, col[n.color], 0.35), { emit: 0.2 }); if (n.side < 0) solid("ball", place(n.curve[0], 0, 0, 0.1 * Math.sqrt(n.s)), mix3(col.plate, col[n.color], 0.35), { emit: 0.2 }); }
    for (const n of list) if (n.ghost) item(n);
    common("cable"); for (const n of list) if (n.beamOn > 0.01) cable({ ...n, color: "read", flowOn: 0 }, n.curve, n.beamOn, { dash: 1, alpha: 0.85, r: 0.04 });

    for (const p of sparks) glows.push([...p.p, 0.24, ...p.c, Math.min(1, p.life * 1.6)]);
    if (glows.length) { gl.depthMask(false); common("spark"); gl.bindVertexArray(sparkVao); gl.bindBuffer(gl.ARRAY_BUFFER, sparkBuf); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(glows.flat()), gl.DYNAMIC_DRAW); gl.drawArrays(gl.POINTS, 0, glows.length); }
    gl.bindVertexArray(null); label(list);
  }
  // Menovky vedľa predmetov. Keď sa prekrývajú, prednosť má tá, na ktorú sa ukazuje, potom prenosy a bližšie predmety.
  function label(list) {
    const most = tall ? `${Math.min(176, Math.floor(view.w / Math.max(2, ...list.map((n) => (n.rows > 1 && n.cols > 4 ? 4 : n.slot[1] < 2 ? 2 : n.cols || 2)))) - 10)}px` : ""; if (tags._most !== most) { tags._most = most; tags.style.setProperty("--most", most || "176px"); for (const n of list) n.w = 0; }
    const g = screen(GATE), size = 2.1 / (2 * Math.tan(FOV / 2) * g[2]) * view.h, b = byId("gate").style;
    b.left = `${g[0] - size / 2}px`; b.top = `${g[1] - size / 2}px`; b.width = b.height = `${size}px`;
    const used = [[g[0] - size / 2, g[1] - size / 2, g[0] + size / 2, g[1] + size / 2]];
    for (const n of list) { const c = screen([n.pos[0], 0.5 * n.s, n.pos[2]]); n.c = c; n.r = WIDE[n.shape] * n.s / (2 * Math.tan(FOV / 2) * c[2]) * view.h; }
    const rank = (n) => (n.up > 0.4 || document.activeElement === n.tag ? 1000 : 0) + (n.flow || n.beam ? 100 : n.dim ? -100 : 0) - n.c[2];
    for (const n of [...list].sort((a, z) => rank(z) - rank(a))) {
      const mini = n.rows > 1 && !n.flow && !n.beam && n.up < 0.4;           // v dave len názov, zvyšok po ukázaní
      if (mini !== n.mini) { n.mini = mini; n.tag.classList.toggle("mini", mini); n.w = 0; }
      if (!n.w) { n.w = n.tag.offsetWidth; n.h = n.tag.offsetHeight; }
      const out = n.c[0] < view.w / 2 ? -1 : 1, tight = n.rows > 1;
      let x = tight ? n.c[0] - n.w / 2 : out < 0 ? n.c[0] - n.r - n.w : n.c[0] + n.r, y = tight ? n.c[1] + n.r * 0.75 : n.c[1] - n.h / 2;
      if (tall) { x = n.c[0] - n.w / 2; y = n.side < 0 ? screen([n.pos[0], TOPS[n.shape] * n.s, n.pos[2]])[1] - n.h - 2 : screen([n.pos[0], 0, n.pos[2] + 0.35 * n.s])[1] + 5; }
      x = clamp(x, 6, view.w - n.w - 6); const box = [x, y, x + n.w, y + n.h], clash = used.some((r) => box[0] < r[2] - 2 && box[2] > r[0] + 2 && box[1] < r[3] - 2 && box[3] > r[1] + 2) || y < 0 || y + n.h > view.h;
      if (!clash) used.push(box);
      const st = n.tag.style; st.transform = `translate(${x.toFixed(1)}px,${y.toFixed(1)}px)`; st.textAlign = tight || tall ? "center" : out < 0 ? "right" : "left"; st.opacity = clash ? 0 : clamp(n.in * 1.6 - 0.6, 0, 1) * (n.dim ? 0.72 : 1); st.pointerEvents = clash ? "none" : "";
    }
  }

  /* ---------- slučka ---------- */
  const stir = (ms) => { busyUntil = Math.max(busyUntil, performance.now() + ms); };
  function frame(now) {
    raf = 0; if (!on || lost || !col) return;
    const quick = drag || now < busyUntil || sparks.length || shocks.length || [...nodes.values()].some((n) => n.flow || n.beam);
    if (now - last >= (quick ? 12 : 30)) {        // v pokoji polovičné tempo, šetrí batériu
      const dt = Math.min(0.05, (now - last) / 1000); last = now; t += dt; step(dt); draw();
      if (still.matches && !drag && !quick) return;
    }
    wake();
  }
  function wake() { if (!raf && on && gl && typeof shown !== "undefined" && shown && !document.hidden) raf = requestAnimationFrame(frame); }
  function show(v) {
    if (v === on) return on; if (v && !init()) return false;
    on = v; stage.classList.toggle("d3", v);
    if (v) { fresh = true; tall = stage.clientWidth < stage.clientHeight * wide; Object.assign(cam, { ...HOME, pitch: home(), yawTo: 0, pitchTo: home(), zoomTo: 1, far: 0, intro: 1 }); for (const n of [...nodes.values()]) drop(n); first = true; live = false; gate = power = 0; shocks = []; sparks = []; last = performance.now(); stir(3000); }
    else { const b = byId("gate").style; b.left = b.top = b.width = b.height = ""; hover = drag = pinch = null; }
    return on;
  }

  /* ---------- myš ---------- */
  function hit(e) { if (!view) return null; const r = stage.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top; return [...nodes.values()].filter((n) => n.c && !n.gone && n.act && Math.hypot(n.c[0] - x, n.c[1] - y) < n.r).sort((a, b) => a.c[2] - b.c[2])[0] || null; }
  function listen() {
    let tapped = 0; const reset = () => { cam.yaw = ((cam.yaw + Math.PI) % TAU + TAU) % TAU - Math.PI; Object.assign(cam, { yawTo: 0, pitchTo: home(), zoomTo: 1 }); stir(1200); wake(); };
    const fingers = new Map(), span = () => { const [a, b] = fingers.values(); return Math.hypot(a.x - b.x, a.y - b.y); };
    cv.addEventListener("pointerdown", (e) => { if (e.button) return; fingers.set(e.pointerId, { x: e.clientX, y: e.clientY }); cv.setPointerCapture(e.pointerId); if (fingers.size === 2) { pinch = { from: span(), zoom: cam.zoomTo }; if (drag) drag.far = 99; return; } if (fingers.size > 2) return; drag = { x: e.clientX, y: e.clientY, far: 0 }; wake(); });
    cv.addEventListener("pointermove", (e) => {
      if (fingers.has(e.pointerId)) fingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pinch) { if (fingers.size === 2) cam.zoomTo = clamp(pinch.zoom * span() / Math.max(20, pinch.from), 0.55, 2.6); }
      else if (drag) { const dx = e.clientX - drag.x, dy = e.clientY - drag.y; drag.x = e.clientX; drag.y = e.clientY; drag.far += Math.abs(dx) + Math.abs(dy); if (drag.far > 4) { cam.yawTo -= dx * 0.0065; cam.pitchTo = clamp(cam.pitchTo + dy * 0.005, 0.1, 1.3); cv.style.cursor = "grabbing"; } }
      else { hover = hit(e); cv.style.cursor = hover ? "pointer" : "grab"; }
      stir(600); wake();
    });
    const up = (e) => { fingers.delete(e.pointerId); if (pinch) { if (!fingers.size) pinch = drag = null; return wake(); } const d = drag; drag = null; cv.style.cursor = "grab"; if (d && d.far <= 4 && e.type === "pointerup") { const n = hit(e); if (n) n.tag.click(); else if (e.pointerType === "touch") { if (e.timeStamp - tapped < 350) reset(); tapped = e.timeStamp; } } wake(); };
    cv.addEventListener("pointerup", up); cv.addEventListener("pointercancel", up); cv.addEventListener("pointerleave", () => { if (!drag) hover = null; });
    cv.addEventListener("wheel", (e) => { e.preventDefault(); cam.zoomTo = clamp(cam.zoomTo * Math.exp(-e.deltaY * 0.0011), 0.55, 2.6); stir(600); wake(); }, { passive: false });
    cv.addEventListener("dblclick", (e) => { if (!hit(e)) reset(); });
    tags.addEventListener("pointerover", (e) => { const g = e.target.closest(".tag"); hover = [...nodes.values()].find((n) => n.tag === g) || null; stir(500); wake(); });
    tags.addEventListener("pointerout", () => { hover = null; }); tags.addEventListener("focusin", () => { stir(500); wake(); });
    byId("gate").addEventListener("pointerenter", () => { stir(500); wake(); }); document.addEventListener("visibilitychange", wake);
  }
  // Ťahanie súborov nad scénou: čo je pod bodom okna (["peer", odtlačok] a podobne) a ktoré zariadenie sa má zdvihnúť, ako keď naň ukazuje myš.
  let aimed = null; const at = (x, y) => hit({ clientX: x, clientY: y })?.act || null;
  function aim(key) { const n = (key && nodes.get("d" + key)) || null; if (n === aimed) return; if (n || hover === aimed) hover = n; aimed = n; stir(600); wake(); }
  // posunie animáciu bez čakania, používajú to testy a obrázky do popisu
  function advance(sec) { if (!on || !col) return; for (let i = 0; i < sec * 60; i++) { t += 1 / 60; step(1 / 60); } draw(); }
  return { show, sync, wake, advance, still, at, aim, get on() { return on; }, get broken() { return broken; }, stats: () => ({ nodes: nodes.size, gate, power, links: [...nodes.values()].filter((n) => n.link === 1).length, t }) };
})();
