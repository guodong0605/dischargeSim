//! 轴对称固定域 Grad–Shafranov 求解。算法与 EXL-50U 的装置参数、文件格式及网页分离。
//! 全部网格由低 Z 到高 Z 逐行排列。
pub mod operator;
mod profile;
#[cfg(target_arch = "wasm32")]
mod wasm;
use operator::Operator;
pub use operator::{Grid, Point};

#[derive(Clone, Copy)]
pub struct Config {
    pub ip: f64,       // 环向等离子体总电流 A，可为负
    pub hint: Point,   // 选轴参考点 (R0,Z0)，单位 m。R0 同时用于剖面权重
    pub fraction: f64, // 两个源项的权重，不能当作物理 βp
    pub pressure: f64, // p' 的外幂 β，形状为 (1-ψN^α)^β
    pub toroidal: f64, // FF' 的外幂 β
    pub alpha_p: f64,  // p' 的内幂 α
    pub alpha_f: f64,  // FF' 的内幂 α
    pub relaxation: f64,
    pub limit: usize,
}
pub struct ResultField {
    pub psi: Vec<f64>,          // Wb/rad，域外 NaN
    pub j: Vec<f64>,            // A/m²，域外零
    pub axis: [f64; 3],         // R、Z、轴磁通
    pub history: Vec<[f64; 3]>, // 每轮 ψ 步长、J 步长、GS 相对残差
    pub converged: bool,
    pub frames: Vec<Vec<f64>>, // 可选快照，依次存轮次、磁轴和域内磁通
    pub current: f64, // 由最终电流密度独立积分，单位 A
}

/// 对给定多边形求解固定域 GS。磁通边界取零，不能据此推算外部真空场。
/// 输入 grid 为 R-Z 均匀网格，polygon 单位 m；返回完整场、收敛证据或明确的错误。
/// 例：let solution = solve_fixed(grid, &polygon, settings)?;
pub fn solve_fixed(grid: Grid, polygon: &[Point], p: Config) -> Result<ResultField, &'static str> {
    solve_traced(grid,polygon,p,0)
}

/// stride 为零时不分配快照。仅记录完成松弛与残差检查的真实迭代。
pub fn solve_traced(grid: Grid, polygon: &[Point], p: Config, stride: usize) -> Result<ResultField, &'static str> {
    if ![
        p.ip,
        p.hint[0],
        p.hint[1],
        p.fraction,
        p.pressure,
        p.toroidal,
        p.alpha_p,
        p.alpha_f,
        p.relaxation,
    ]
    .iter()
    .all(|x| x.is_finite())
        || p.ip == 0.0
        || p.hint[0] <= 0.0
        || !(0.0..=1.0).contains(&p.fraction)
        || p.pressure <= 0.0
        || p.toroidal <= 0.0
        || p.alpha_p <= 0.0
        || p.alpha_f <= 0.0
        || p.relaxation <= 0.0
        || p.relaxation > 1.0
        || p.limit == 0
        || p.limit > 1000
    {
        return Err("parameters");
    }
    let op = Operator::new(grid, polygon)?;
    let area = grid.dr * grid.dz;
    let count = op.nodes.len() as f64;
    let mut j = vec![0.0; grid.nr * grid.nz];
    for &k in &op.nodes {
        j[k] = p.ip / (count * area);
    }
    let mut psi = op.solve(&profile::source(&op, &j));
    let mut axis = profile::magnetic_axis(&op, &psi, p)?;
    j = profile::density(&op, &psi, axis[2], p)?;
    let mut frames = Vec::new();
    let mut history = Vec::new();
    let mut converged = false;
    for _ in 0..p.limit {
        // 冻结本轮电流，解线性方程。只在外层 Picard 迭代中松弛磁通。
        let linear = op.solve(&profile::source(&op, &j));
        let mut delta = 0.0;
        for &k in &op.nodes {
            let old = psi[k];
            psi[k] += p.relaxation * (linear[k] - old);
            delta += (psi[k] - old).powi(2);
        }
        axis = profile::magnetic_axis(&op, &psi, p)?;
        let next = profile::density(&op, &psi, axis[2], p)?;
        // 必须以新 J 检查新 ψ。只看线性方程的误差会把第一轮误报成平衡。
        let lhs = op.apply(&psi);
        let rhs = profile::source(&op, &next);
        let relative = |a: &[f64], b: &[f64]| {
            let mut error = 0.0;
            let mut norm = 0.0;
            for &k in &op.nodes {
                error += (a[k] - b[k]).powi(2);
                norm += b[k] * b[k];
            }
            (error / norm).sqrt()
        };
        let step = (delta / count).sqrt() / axis[2].abs();
        let j_step = relative(&j, &next);
        let gs = relative(&lhs, &rhs);
        if !(step + j_step + gs).is_finite() {
            return Err("nonfinite");
        }
        history.push([step, j_step, gs]);
        if stride > 0 && (history.len()-1) % stride == 0 {
            let mut frame = vec![f64::NAN; psi.len()+4];
            frame[0] = history.len() as f64;
            frame[1..4].copy_from_slice(&axis);
            for &k in &op.nodes { frame[4+k]=psi[k]; }
            frames.push(frame);
        }
        j = next;
        if step < 1e-5 && j_step < 1e-5 && gs < 1e-4 {
            converged = true;
            break;
        }
    }
    let current = j.iter().sum::<f64>() * area;
    let mut masked = vec![f64::NAN; psi.len()];
    for k in op.nodes {
        masked[k] = psi[k];
    }
    Ok(ResultField {
        psi: masked,
        j,
        axis,
        history,
        frames,
        converged,
        current,
    })
}

pub mod electromagnetic;
pub mod wall;
