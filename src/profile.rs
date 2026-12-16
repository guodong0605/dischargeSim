//! 固定域中的主磁轴与电流剖面。输入 ψ 的单位统一为 Wb/rad。
use crate::{operator::Operator, Config};
const MU0: f64 = 4.0 * std::f64::consts::PI * 1e-7;

// 从八邻域的极值中选取距离参考轴最近的候选，负电流对应磁通极小值。
pub(crate) fn magnetic_axis(
    op: &Operator,
    psi: &[f64],
    p: Config,
) -> Result<[f64; 3], &'static str> {
    let g = op.grid;
    let mut best = f64::INFINITY;
    let mut center = None;
    let patch = |k: usize| {
        let n = g.nr;
        [
            k - n - 1,
            k - n,
            k - n + 1,
            k - 1,
            k,
            k + 1,
            k + n - 1,
            k + n,
            k + n + 1,
        ]
    };
    for &k in &op.nodes {
        if patch(k)
            .iter()
            .any(|&i| p.ip.signum() * (psi[i] - psi[k]) > 0.0)
        {
            continue;
        }
        let [r, z] = g.point(k);
        let dist = (r - p.hint[0]).powi(2) + (z - p.hint[1]).powi(2);
        if dist < best {
            best = dist;
            center = Some(k);
        }
    }
    let k = center.ok_or("axis")?;
    let [r, z] = g.point(k);
    // 在 3×3 模板上最小二乘拟合二次曲面。以下是规则网格上六个系数的解析解。
    let [a, b, c, d, e, f, h, i, j] = patch(k).map(|id| psi[id]);
    let gr = (c + f + j - a - d - h) / (6.0 * g.dr);
    let gz = (h + i + j - a - b - c) / (6.0 * g.dz);
    let rr = (a + c + d + f + h + j - 2.0 * (b + e + i)) / (3.0 * g.dr * g.dr);
    let zz = (a + b + c + h + i + j - 2.0 * (d + e + f)) / (3.0 * g.dz * g.dz);
    let rz = (a - c - h + j) / (4.0 * g.dr * g.dz);
    let constant =
        (a + b + c + d + e + f + h + i + j) / 9.0 - (rr * g.dr * g.dr + zz * g.dz * g.dz) / 3.0;
    let det = rr * zz - rz * rz;
    if det <= 0.0 || p.ip.signum() * (rr + zz) >= 0.0 {
        return Err("axis");
    }
    let dr = (rz * gz - zz * gr) / det;
    let dz = (rz * gr - rr * gz) / det;
    if dr.abs() > g.dr || dz.abs() > g.dz {
        return Ok([r, z, e]);
    }
    Ok([r + dr, z + dz, constant + 0.5 * (gr * dr + gz * dz)])
}

// 已知边界 ψ=0，故 1-ψN=ψ/ψ轴。两项对应 R p' 和 FF'/(μ0 R)，最后以 Ip 归一化。
pub(crate) fn density(
    op: &Operator,
    psi: &[f64],
    axis: f64,
    p: Config,
) -> Result<Vec<f64>, &'static str> {
    let mut j = vec![0.0; psi.len()];
    let mut sum = 0.0;
    for &k in &op.nodes {
        let ratio = op.grid.point(k)[0] / p.hint[0];
        let u = (psi[k] / axis).clamp(0.0, 1.0);
        // 与自由边界共用同一幂函数。α=1 直接用 u，保留旧工况的数值精度。
        let shape = |alpha: f64, beta: f64| {
            let base = if alpha == 1.0 { u } else { 1.0 - (1.0 - u).powf(alpha) };
            base.powf(beta)
        };
        j[k] = p.fraction * ratio * shape(p.alpha_p, p.pressure)
            + (1.0 - p.fraction) / ratio * shape(p.alpha_f, p.toroidal);
        sum += j[k];
    }
    if !sum.is_finite() || sum <= 0.0 {
        return Err("profile");
    }
    let amplitude = p.ip / (sum * op.grid.dr * op.grid.dz);
    for &k in &op.nodes {
        j[k] *= amplitude;
    }
    Ok(j)
}

pub(crate) fn source(op: &Operator, j: &[f64]) -> Vec<f64> {
    let mut rhs = vec![0.0; j.len()];
    for &k in &op.nodes {
        rhs[k] = -MU0 * op.grid.point(k)[0] * j[k];
    }
    rhs
}
