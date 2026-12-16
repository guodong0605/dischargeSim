// LCFS 几何计算。输入控制点和长度均采用 m，κ、δ 无量纲。此模块不依赖网页和装置数据。
// 示例：const base = describe(sampleBoundary(points))
//       const taller = reshape(points, base, { ...base, kappa: 2 })

// 和 engine/targets.py 保持一致。次级 X 点和打击点不改变 LCFS 轮廓。
export function isBoundaryPoint(p) {
  return p.kind === 'lcfs' || p.kind === 'x'
}

// 初次微调只显示 8 个轮廓点。优先保留主 X 点和四个极值，再平分最长的可分弧段。
// 返回原始点的下标，切换显示方式不重采样曲线，也不丢失导入工况的权重。
export function boundaryHandles(points, limit = 8) {
  const ids = points.map((_, i) => i).filter((i) => isBoundaryPoint(points[i]))
  if (ids.length <= limit) return new Set(ids)
  const keep = new Set(ids.filter((i) => points[i].kind === 'x'))
  for (const key of ['r', 'z']) {
    const coords = ids.map((i) => points[i][key])
    keep.add(ids[coords.indexOf(Math.max(...coords))])
    keep.add(ids[coords.indexOf(Math.min(...coords))])
  }
  const start = ids.findIndex((i) => keep.has(i))
  const loop = [...ids.slice(start), ...ids.slice(0, start + 1)]
  const arc = [0]
  for (let j = 1; j < loop.length; j++) {
    const a = points[loop[j - 1]],
      b = points[loop[j]]
    arc.push(arc[j - 1] + Math.hypot(b.r - a.r, b.z - a.z))
  }
  while (keep.size < limit) {
    let length = -1,
      next,
      left = 0
    for (let j = 1; j < loop.length; j++) {
      if (!keep.has(loop[j])) continue
      if (j > left + 1 && arc[j] - arc[left] > length) {
        length = arc[j] - arc[left]
        const mid = arc[left] + length / 2
        let best = left + 1
        for (let k = left + 2; k < j; k++) if (Math.abs(arc[k] - mid) < Math.abs(arc[best] - mid)) best = k
        next = loop[best]
      }
      left = j
    }
    keep.add(next)
  }
  return keep
}

// 以相邻可见点为固定端。用三次函数将位移平滑减到零，避免只移动一个密集节点产生尖峰。
// t 按原插值段的个数计算，连续拖动时权重不随坐标变化，拖回原位也能还原邻点。
export function moveHandle(points, handles, index, position) {
  const p = points[index]
  const dr = (position.r ?? p.r) - p.r,
    dz = (position.z ?? p.z) - p.z
  if (handles && isBoundaryPoint(p)) {
    const order = points.map((_, i) => i).filter((i) => isBoundaryPoint(points[i]))
    const start = order.indexOf(index)
    for (const direction of [-1, 1]) {
      const neighbors = []
      for (let j = 1; j < order.length; j++) {
        const i = order[(start + direction * j + order.length) % order.length]
        if (handles.has(i) || points[i].kind === 'x') break
        neighbors.push(points[i])
      }
      neighbors.forEach((node, j) => {
        const t = 1 - (j + 1) / (neighbors.length + 1)
        const w = t * t * (3 - 2 * t)
        node.r += dr * w
        node.z += dz * w
      })
    }
  }
  Object.assign(p, position)
}

// 逐段取 20 个点，闭合时不重复首点。普通节点共享切线，主 X 点两侧采用各自的单侧切线。
export function sampleBoundary(points) {
  const nodes = points.filter(isBoundaryPoint)
  const curve = []
  const n = nodes.length
  for (let i = 0; i < n; i++) {
    const before = nodes[(i + n - 1) % n],
      a = nodes[i],
      b = nodes[(i + 1) % n],
      after = nodes[(i + 2) % n]
    for (let j = 0; j < 20; j++) {
      const t = j / 20
      curve.push(
        ['r', 'z'].map((k) => {
          const d = b[k] - a[k]
          const m = a.kind === 'x' ? d : (b[k] - before[k]) / 2
          const s = b.kind === 'x' ? d : (after[k] - a[k]) / 2
          return a[k] + d * t * t * (3 - 2 * t) + m * t * (1 - t) ** 2 - s * t * t * (1 - t)
        }),
      )
    }
  }
  return curve
}

// 与 gsFit 的 rust/src/plasma.rs 对齐，取 LCFS 极值计算几何中心和伸长比。
// 上、下三角形变分别取最高点、最低点相对几何中心的向内位移除以小半径。
export function describe(curve) {
  let left = Infinity,
    right = -Infinity,
    top = curve[0],
    bottom = curve[0]
  for (const point of curve) {
    left = Math.min(left, point[0])
    right = Math.max(right, point[0])
    if (point[1] > top[1]) top = point
    if (point[1] < bottom[1]) bottom = point
  }
  if (!(right > left && top[1] > bottom[1])) return null
  const r0 = (left + right) / 2,
    a = (right - left) / 2
  // 上下对称时，极值相加的舍入余量可能在 10⁻¹⁶ m 量级。
  const zero = (x) => (Math.abs(x) < 1e-14 ? 0 : x)
  return {
    r0,
    z0: zero((top[1] + bottom[1]) / 2),
    a,
    kappa: (top[1] - bottom[1]) / (2 * a),
    deltaTop: zero((r0 - top[0]) / a),
    deltaBottom: zero((r0 - bottom[0]) / a),
  }
}

// 新建光滑 D 形。gsFit 绘图函数以相位角为参数。此处输入几何 δ，必须先取 asin，
// 才能使上、下顶点的半径恰好为 R₀ − aδ。24 个节点包含四个主方向。
export function makeD(shape) {
  return Array.from({ length: 24 }, (_, i) => {
    const theta = (2 * Math.PI * i) / 24
    const sin = Math.sin(theta)
    const delta = sin >= 0 ? shape.deltaTop : shape.deltaBottom
    return {
      r: shape.r0 + shape.a * Math.cos(theta + Math.asin(delta) * sin),
      z: shape.z0 + shape.kappa * shape.a * sin,
      kind: 'lcfs',
      weight: 1,
    }
  })
}

// 平移和伸缩保持轮廓上各点的相对位置。调 δ 时，按相同归一化高度下
// 新、旧 D 形的半径差移动原有节点，保留用户绘制的局部细节、X 点尖角和权重。
// 每次从同一份原始轮廓生成，拖动滑块不会产生逐次累积的几何误差。
export function reshape(points, base, target) {
  const changingDelta = target.deltaTop !== base.deltaTop || target.deltaBottom !== base.deltaBottom
  const updated = points.map((p) => {
    if (!isBoundaryPoint(p)) return { ...p }
    let u = (p.r - base.r0) / base.a
    const v = (p.z - base.z0) / (base.a * base.kappa)
    if (changingDelta) {
      const key = v >= 0 ? 'deltaTop' : 'deltaBottom'
      const oldPhase = Math.asin(base[key]) * v
      // 固定高度下 D 形分为内、外两支。两支的中点为 −v sin(asin(δ)·v)。
      const angle = Math.asin(Math.max(-1, Math.min(1, v)))
      const theta = u < -v * Math.sin(oldPhase) ? Math.PI - angle : angle
      u += Math.cos(theta + Math.asin(target[key]) * v) - Math.cos(theta + oldPhase)
    }
    return { ...p, r: target.r0 + target.a * u, z: target.z0 + target.kappa * target.a * v }
  })
  // 离散控制点的内外侧极值可能略微偏移。调整 δ 后重新定标，保持指定的中心和宽度。
  if (changingDelta) {
    const measured = describe(sampleBoundary(updated))
    if (measured)
      for (const p of updated) {
        if (isBoundaryPoint(p)) p.r = target.r0 + (target.a * (p.r - measured.r0)) / measured.a
      }
  }
  return updated
}

// 自交检查基于求解器实际使用的折线。相邻线段共享端点，只有非相邻线段参与相交判断。
function crosses(a, b, c, d) {
  for (let k = 0; k < 2; k++) {
    if (Math.max(a[k], b[k]) < Math.min(c[k], d[k]) || Math.max(c[k], d[k]) < Math.min(a[k], b[k]))
      return false
  }
  const side = (a, b, c) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
  return side(a, b, c) * side(a, b, d) <= 0 && side(c, d, a) * side(c, d, b) <= 0
}

// 超出限制器时提示用户。固定域求解允许设计目标与限制器相交，实际 LCFS 需自由回算。
function inside([r, z], wall) {
  let within = false
  for (let i = 0, j = wall.length - 1; i < wall.length; j = i++) {
    const [a, b] = wall[j],
      [c, d] = wall[i]
    if (b > z !== d > z && r < a + ((z - b) * (c - a)) / (d - b)) within = !within
  }
  return within
}

export function checkBoundary(curve, bounds, limiter) {
  if (curve.length < 80) return { error: '闭合边界至少需要 4 个点，只计入 LCFS 点和主 X 点。' }
  const [left, right, bottom, top] = bounds
  let area = 0
  const n = curve.length
  for (let i = 0; i < n; i++) {
    const a = curve[i],
      b = curve[(i + 1) % n]
    if (!(a[0] > left && a[0] < right && a[1] > bottom && a[1] < top))
      return { error: '边界超出计算范围，请缩小轮廓或移动中心。' }
    if (Math.hypot(a[0] - b[0], a[1] - b[1]) < 1e-9) return { error: '边界点重合，请分开或删除重复点。' }
    area += a[0] * b[1] - a[1] * b[0]
    for (let j = i + 2; j < n; j++) {
      if (i === 0 && j === n - 1) continue
      if (crosses(a, b, curve[j], curve[(j + 1) % n]))
        return { error: '边界自交，请调整形状或检查点的顺序。' }
    }
  }
  if (Math.abs(area) < 2e-4) return { error: '闭合面积过小，请增大小半径或伸长比。' }
  return { outside: curve.some((p) => !inside(p, limiter)) }
}
