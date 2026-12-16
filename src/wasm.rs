//! 无外部依赖的浏览器接口。每次调用独立分配、计算、复制、释放，不缓存上一工况。
//! 用法见 web/engine.js 的 runCase。输入输出共用一块 f64 缓冲区，所有物理值均为 SI。
use crate::{operator::Operator, solve_traced, Config, Grid};

#[no_mangle]
pub extern "C" fn allocate(len: usize) -> *mut f64 {
    Box::into_raw(vec![0.0; len].into_boxed_slice()) as *mut f64
}

// 指针由同一模块的 allocate 返回，网页在 finally 中以原始长度释放，不能二次释放。
#[no_mangle]
pub unsafe extern "C" fn release(ptr: *mut f64, len: usize) {
    drop(Box::from_raw(std::ptr::slice_from_raw_parts_mut(ptr, len)));
}

#[no_mangle]
pub unsafe extern "C" fn solve(ptr: *mut f64, len: usize) -> u32 {
    // 旧版单文件网页保留 16 项头部，两个内幂都为 1。
    solve_domain(ptr, len, 16)
}

#[no_mangle]
pub unsafe extern "C" fn solve_profile(ptr: *mut f64, len: usize) -> u32 {
    // 工作台在多边形前追加 αp 与 αF 两项，返回数据的排列不变。
    solve_domain(ptr, len, 18)
}

unsafe fn solve_domain(ptr: *mut f64, len: usize, header: usize) -> u32 {
    let data = std::slice::from_raw_parts_mut(ptr, len);
    if len < header {
        return 1;
    }
    let nr = data[0] as usize;
    let nz = data[1] as usize;
    let points = data[2] as usize;
    let limit = data[3] as usize;
    if nr < 5
        || nz < 5
        || nr > 161
        || nz > 193
        || limit > 1000
        || points > (len - header) / 2
        || len < 8 + 3 * limit + 2 * nr * nz
    {
        return 1;
    }
    let grid = Grid {
        nr,
        nz,
        r_min: data[4],
        z_min: data[6],
        dr: (data[5] - data[4]) / (nr - 1) as f64,
        dz: (data[7] - data[6]) / (nz - 1) as f64,
    };
    let cfg = Config {
        ip: data[8],
        hint: [data[9], data[10]],
        fraction: data[11],
        pressure: data[12],
        toroidal: data[13],
        alpha_p: if header == 18 { data[16] } else { 1.0 },
        alpha_f: if header == 18 { data[17] } else { 1.0 },
        relaxation: data[14],
        limit,
    };
    let polygon: Vec<_> = data[header..header + points * 2]
        .chunks_exact(2)
        .map(|x| [x[0], x[1]])
        .collect();
    // 第 16 个槽位为快照间隔，旧调用方填零，原有结果排列保持不变。
    let stride = data[15] as usize;
    if stride>0 && len<8+3*limit+2*nr*nz+limit.div_ceil(stride)*(nr*nz+4) {return 1;}
    let field = match solve_traced(grid, &polygon, cfg,stride) {
        Ok(value) => value,
        Err(error) => {
            return match error {
                "grid" | "parameters" => 1,
                "domain" | "cut" => 2,
                "pivot" => 3,
                "axis" => 4,
                _ => 5,
            }
        }
    };
    data[0] = field.history.len() as f64;
    data[1] = if field.converged { 1.0 } else { 0.0 };
    data[2..5].copy_from_slice(&field.axis);
    data[5] = field.current;
    data[6] = field.frames.len() as f64;
    let mut pos = 8;
    for triple in field.history {
        data[pos..pos + 3].copy_from_slice(&triple);
        pos += 3;
    }
    data[pos..pos + nr * nz].copy_from_slice(&field.psi);
    pos += nr * nz;
    data[pos..pos + nr * nz].copy_from_slice(&field.j);
    pos+=nr*nz;
    for frame in field.frames {
        data[pos..pos+frame.len()].copy_from_slice(&frame);
        pos+=frame.len();
    }
    0
}

/// 独立制造解。矩形上 ψ=(R²-a²)(b²-R²)(c²-Z²) 在四边为零。
/// 直接使用解析 Δ*ψ 反解，返回最大绝对误差，用于评估网格加密的精度阶。
#[no_mangle]
pub extern "C" fn manufactured(n: usize) -> f64 {
    if n < 4 || n > 96 {
        return f64::NAN;
    }
    let h = 1.0 / n as f64;
    let g = Grid {
        nr: n + 3,
        nz: n + 3,
        r_min: 0.5 - h,
        z_min: -0.5 - h,
        dr: h,
        dz: h,
    };
    let polygon = [[0.5, -0.5], [1.5, -0.5], [1.5, 0.5], [0.5, 0.5]];
    let Ok(op) = Operator::new(g, &polygon) else {
        return f64::NAN;
    };
    let mut rhs = vec![0.0; g.nr * g.nz];
    let mut exact = rhs.clone();
    for &k in &op.nodes {
        let [r, z] = g.point(k);
        let radial = (r * r - 0.25) * (2.25 - r * r);
        exact[k] = radial * (0.25 - z * z);
        rhs[k] = -8.0 * r * r * (0.25 - z * z) - 2.0 * radial;
    }
    let psi = op.solve(&rhs);
    op.nodes
        .iter()
        .map(|&k| (psi[k] - exact[k]).abs())
        .fold(0.0, f64::max)
}

// 以下入口同样由 allocate 提供连续内存，调用前在宿主端核对形状，返回前复制数据。
#[no_mangle]
pub unsafe extern "C" fn rings(ptr: *mut f64, len: usize, np: usize, ns: usize) -> u32 {
    if np > 2000000 || ns > 100000 || len != 5 * np + 4 * ns {
        return 1;
    }
    let data = std::slice::from_raw_parts_mut(ptr, len);
    let (points, tail) = data.split_at_mut(2 * np);
    let (sources, out) = tail.split_at_mut(4 * ns);
    crate::electromagnetic::response(points, sources, out);
    0
}

#[no_mangle]
pub unsafe extern "C" fn wall_replay(
    ptr: *mut f64,
    len: usize,
    nt: usize,
    n: usize,
    nc: usize,
) -> u32 {
    if nt < 2
        || nt > 50000
        || n == 0
        || n > 500
        || nc > 1000
        || len != 1 + nt + nt * nc + n + n * nc + nt * n
    {
        return 1;
    }
    let data = std::slice::from_raw_parts_mut(ptr, len);
    let (dt, tail) = data.split_at_mut(1);
    let (times, tail) = tail.split_at_mut(nt);
    let (input, tail) = tail.split_at_mut(nt * nc);
    let (tau, tail) = tail.split_at_mut(n);
    let (gain, out) = tail.split_at_mut(n * nc);
    crate::wall::replay(times, input, tau, gain, dt[0], out);
    0
}
/// 逐对计算外边界的单位电流磁通，不先对源求和。行是边界点，列是等离子体网格点。
#[no_mangle]
pub unsafe extern "C" fn transfer(ptr: *mut f64, len: usize, np: usize, ns: usize) -> u32 {
    if np > 1000 || ns > 40000 || len != 2 * np + 4 * ns + np * ns {
        return 1;
    }
    let data = std::slice::from_raw_parts_mut(ptr, len);
    let (points, tail) = data.split_at_mut(2 * np);
    let (sources, out) = tail.split_at_mut(4 * ns);
    for (j, p) in points.chunks_exact(2).enumerate() {
        for (i, s) in sources.chunks_exact(4).enumerate() {
            out[j * ns + i] =
                crate::electromagnetic::ring([p[0], p[1]], [s[0], s[1], s[2], s[3]])[2];
        }
    }
    0
}
