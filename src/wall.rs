//! 稳定模态的壁电流递推。无装置常量。每炮从通电前开始，第一拍壁电流为零。
//! 输入时间 s、时间×驱动量、时间常数 s、按模态存放的增量增益以及参考步长 s。
//! 输出时间×状态。例见 engine/shots.py。投影至壁段和探针由外部矩阵完成。
pub fn replay(
    times: &[f64],
    input: &[f64],
    tau: &[f64],
    gain: &[f64],
    dt_ref: f64,
    out: &mut [f64],
) {
    let n = tau.len();
    let channels = gain.len() / n;
    out[..n].fill(0.0);
    for k in 1..times.len() {
        let dt = times[k] - times[k - 1];
        for j in 0..n {
            let mut drive = 0.0;
            for i in 0..channels {
                let u = k * channels + i;
                drive += gain[j * channels + i] * (input[u] - input[u - channels]);
            }
            let q = dt / tau[j];
            // 增益已含参考步长的解析积分。换采样周期时按线性磁链变化率修正。
            let correction = if (dt - dt_ref).abs() < 1e-12 {
                1.0
            } else {
                let q0 = dt_ref / tau[j];
                ((-q).exp_m1() / q) / ((-q0).exp_m1() / q0)
            };
            out[k * n + j] = (-q).exp() * out[(k - 1) * n + j] + correction * drive;
        }
    }
}
