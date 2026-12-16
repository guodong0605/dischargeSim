// 冻结最近一次收敛的 GS 磁面，预览改变幂指数和权重后的电流、压力与 βp。
// 示例 const view = previewProfile(result, plasma)
//      const fp_ratio = view?.weightForBeta(0.3)
// 这里保持原磁轴、LCFS 和 ψ 不变。修改参数后仍需重新求解 GS 才能确认平衡位形。

const mu0 = 4e-7 * Math.PI

// 边界压强取零。S(x) 为从归一化磁通 x 到边界 1 的压力形状积分。
// 与 engine/profiles.py 使用相同的 4096 个区间，累积梯形只需计算一次。
function pressureIntegral(alpha, beta) {
  const n = 4096
  const sums = new Float64Array(n + 1)
  let right = 0
  for (let i = n - 1; i >= 0; i--) {
    const left = (1 - (i / n) ** alpha) ** beta
    sums[i] = sums[i + 1] + (left + right) / (2 * n)
    right = left
  }
  return (x) => {
    const u = n * x
    const i = Math.min(n - 1, Math.floor(u))
    return sums[i] + (u - i) * (sums[i + 1] - sums[i])
  }
}

// result 取 fixed 或 free 的已收敛结果，plasma 来自当前输入框，单位为 A、m。
// 返回的压力用 Pa，电流密度用 A/m²。磁面或输入无效时返回 null。
export function previewProfile(result, plasma) {
  if (!result?.converged || !plasma?.profile) return null
  const { J, psi, axisPsi, edgePsi } = result
  const [nr, nz] = result.grid ?? []
  const [rMin, rMax, zMin, zMax] = result.bounds ?? []
  const z = result.axis?.[1]
  const { Ip_A: ip, R0_m: r0, profile } = plasma
  const { fp_ratio: w, alpha_p: ap, beta_p: bp, alpha_f: af, beta_f: bf } = profile
  const perimeter = result.profiles?.perimeter_m
  if (
    ![rMin, rMax, zMin, zMax, z, axisPsi, edgePsi, ip, r0, w, ap, bp, af, bf, perimeter].every(
      Number.isFinite,
    ) ||
    !(nr >= 2 && nz >= 2 && J?.length === nz && psi?.length === nz) ||
    !(rMax > rMin && rMin > 0 && zMax > zMin && z >= zMin && z <= zMax) ||
    !(w >= 0 && w <= 1 && Math.min(ap, bp, af, bf, r0, perimeter) > 0) ||
    (axisPsi - edgePsi) * ip <= 0
  )
    return null

  const dr = (rMax - rMin) / (nr - 1)
  const dz = (zMax - zMin) / (nz - 1)
  const area = dr * dz
  const radii = Array.from({ length: nr }, (_, j) => rMin + j * dr)
  const integral = pressureIntegral(ap, bp)
  const zIndex = (z - zMin) / dz
  const lower = Math.min(nz - 2, Math.floor(zIndex))
  const fraction = zIndex - lower
  const pressureSlice = Array(nr).fill(0)
  const toroidalSlice = Array(nr).fill(0)
  let A = 0,
    B = 0,
    momentR = 0,
    momentZ = 0,
    volume = 0,
    pressureSum = 0

  for (let i = 0; i < nz; i++) {
    if (J[i]?.length !== nr || psi[i]?.length !== nr) return null
    // 磁轴一般位于相邻两行之间。先求各格的电流密度分量，再沿 Z 线性插值。
    const sliceWeight = i === lower ? 1 - fraction : i === lower + 1 ? fraction : 0
    for (let j = 0; j < nr; j++) {
      // 自由边界的外部磁岛也可能有 0 < ψN < 1，只保留上次解的主电流区。
      if (J[i][j] === 0) continue
      if (!Number.isFinite(J[i][j]) || !Number.isFinite(psi[i][j])) return null
      const x = Math.min(1, Math.max(0, (psi[i][j] - axisPsi) / (edgePsi - axisPsi)))
      const r = radii[j]
      const pressure = (r / r0) * (1 - x ** ap) ** bp
      const toroidal = (r0 / r) * (1 - x ** af) ** bf
      A += pressure
      B += toroidal
      // 电流通过 R-Z 截面，重心只用 Jφ 加权。下方压强按体积平均，另有 R 因子。
      const density = w * pressure + (1 - w) * toroidal
      momentR += density * r
      momentZ += density * (zMin + i * dz)
      pressureSlice[j] += sliceWeight * pressure
      toroidalSlice[j] += sliceWeight * toroidal
      // 环形体积元为 2πR dR dZ，求平均时公共因子抵消。
      volume += r
      pressureSum += r * integral(x)
    }
  }
  if (!(A > 0 && B > 0 && volume > 0)) return null

  // 每次改变权重都重新归一化，负 Ip 的两项电流密度也应为负。
  const shape = w * A + (1 - w) * B
  const amplitude = ip / (area * shape)
  const pressureScale = ((axisPsi - edgePsi) * amplitude * w) / r0
  const meanPressure = pressureScale * (pressureSum / volume)
  const edgeB = (mu0 * Math.abs(ip)) / perimeter
  const betaFactor = (2 * mu0) / edgeB ** 2
  const K = (betaFactor * (axisPsi - edgePsi) * ip * (pressureSum / volume)) / (r0 * area)
  const betap = (K * w) / shape
  const betaMax = K / A
  if (![amplitude, pressureScale, meanPressure, betap, betaMax].every(Number.isFinite) || betaMax <= 0)
    return null

  // βp(w) = K w / [A w + B (1 − w)]，βmax = K/A。按比值反解可保留两个端点。
  function weightForBeta(value) {
    if (!Number.isFinite(value) || value < 0 || value > betaMax) return null
    const t = value / betaMax
    return (t * B) / ((1 - t) * A + t * B)
  }

  const pressure = pressureSlice.map((v) => amplitude * w * v)
  const toroidal = toroidalSlice.map((v) => amplitude * (1 - w) * v)
  return {
    betap,
    currentCentroid_m: [momentR / shape, momentZ / shape],
    meanPressure_Pa: meanPressure,
    axisPressure_Pa: pressureScale * integral(0),
    amplitude_A_m2: amplitude,
    IpPressure_A: w === 0 ? 0 : amplitude * area * w * A,
    IpToroidal_A: w === 1 ? 0 : amplitude * area * (1 - w) * B,
    radial: {
      r_m: radii,
      z_m: z,
      total_A_m2: pressure.map((v, j) => v + toroidal[j]),
      pressure_A_m2: pressure,
      toroidal_A_m2: toroidal,
    },
    betaMax,
    weightForBeta,
  }
}
