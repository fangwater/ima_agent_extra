use std::io::{Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use image::{ImageFormat, Rgb, RgbImage};
use serde_json::Value;
use tempfile::tempdir;

fn project_root() -> PathBuf {
    // CARGO_MANIFEST_DIR is <root>/rust/luna-ocrd
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf()
}

fn http_unix_request(
    sock: &Path,
    method: &str,
    path: &str,
    content_type: Option<&str>,
    body: &[u8],
) -> (u16, Value) {
    let mut stream = UnixStream::connect(sock).expect("connect UDS");
    stream
        .set_read_timeout(Some(Duration::from_secs(30)))
        .unwrap();
    let mut req = format!(
        "{method} {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nContent-Length: {}\r\n",
        body.len()
    );
    if let Some(ct) = content_type {
        req.push_str(&format!("Content-Type: {ct}\r\n"));
    }
    req.push_str("\r\n");
    stream.write_all(req.as_bytes()).unwrap();
    if !body.is_empty() {
        stream.write_all(body).unwrap();
    }
    stream.flush().unwrap();

    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).unwrap();
    let raw_str = String::from_utf8_lossy(&raw);
    let (head, body_str) = raw_str
        .split_once("\r\n\r\n")
        .expect("valid HTTP response");
    let status: u16 = head
        .lines()
        .next()
        .unwrap()
        .split_whitespace()
        .nth(1)
        .unwrap()
        .parse()
        .unwrap();
    let json: Value = serde_json::from_str(body_str.trim()).expect("JSON response body");
    (status, json)
}

fn make_three_line_png(w: u32, h: u32) -> Vec<u8> {
    let mut img = RgbImage::from_pixel(w, h, Rgb([255, 255, 255]));
    for &y in &[40u32, 135, 410] {
        for dy in 0..3 {
            for x in 70..=835 {
                if x < w && y + dy < h {
                    img.put_pixel(x, y + dy, Rgb([0, 0, 0]));
                }
            }
        }
    }
    let mut buf = Vec::new();
    img.write_to(&mut std::io::Cursor::new(&mut buf), ImageFormat::Png)
        .unwrap();
    buf
}

#[test]
fn daemon_uds_endpoints_sandbox_bomb_and_sigterm() {
    let root = project_root();
    let dylib = luna_ocrd::config::DaemonConfig::resolve_default_ort_dylib(&root);
    let models = luna_ocrd::config::DaemonConfig::resolve_default_models_dir(&root);
    if !dylib.is_file() || !models.join("ch_PP-OCRv4_det_infer.onnx").is_file() {
        // Skip only if host OCR assets are absent
        eprintln!("Skipping daemon integration test: ORT/models not found");
        return;
    }

    let tmp_allowed = tempdir().unwrap();
    let tmp_outside = tempdir().unwrap();
    let sock_path = tmp_allowed.path().join("luna-ocrd.sock");

    let img_bytes = make_three_line_png(900, 450);
    let img_path = tmp_allowed.path().join("three-line.png");
    std::fs::write(&img_path, &img_bytes).unwrap();

    let outside_img = tmp_outside.path().join("secret.png");
    std::fs::write(&outside_img, &img_bytes).unwrap();

    // Large bomb image exceeding --max-pixels 500000
    let bomb_img = RgbImage::from_pixel(1000, 1000, Rgb([255, 255, 255]));
    let mut bomb_bytes = Vec::new();
    bomb_img
        .write_to(&mut std::io::Cursor::new(&mut bomb_bytes), ImageFormat::Png)
        .unwrap();

    let bin = env!("CARGO_BIN_EXE_luna-ocrd");
    let mut child = Command::new(bin)
        .arg("--socket")
        .arg(&sock_path)
        .arg("--base-dir")
        .arg(&root)
        .arg("--allowed-root")
        .arg(tmp_allowed.path())
        .arg("--workers")
        .arg("2")
        .arg("--intra-threads")
        .arg("1")
        .arg("--max-pixels")
        .arg("500000")
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn luna-ocrd");

    // Wait for socket to become ready
    let deadline = Instant::now() + Duration::from_secs(20);
    while !sock_path.exists() {
        assert!(
            Instant::now() < deadline,
            "luna-ocrd did not bind socket in time"
        );
        std::thread::sleep(Duration::from_millis(50));
    }

    // Verify 0600 permissions on Unix socket
    let mode = std::fs::metadata(&sock_path).unwrap().permissions().mode() & 0o777;
    assert_eq!(mode, 0o600, "socket permissions must be 0600");

    // 1. GET /health
    let (st, health) = http_unix_request(&sock_path, "GET", "/health", None, &[]);
    assert_eq!(st, 200);
    assert_eq!(health["status"], "ok");
    assert_eq!(health["workers"], 2);
    assert_eq!(health["models_loaded"], true);
    assert!(health["rss_mb"].as_f64().unwrap() > 0.0);

    // 2. POST /recognize (path inside sandbox)
    let req_body = serde_json::json!({ "path": img_path.to_str().unwrap() })
        .to_string()
        .into_bytes();
    let (st, rec) = http_unix_request(
        &sock_path,
        "POST",
        "/recognize",
        Some("application/json"),
        &req_body,
    );
    assert_eq!(st, 200, "rec={rec}");
    assert_eq!(rec["h_tables"].as_array().unwrap().len(), 1);
    assert_eq!(rec["grids"].as_array().unwrap().len(), 0);
    assert_eq!(rec["width"], 900);
    assert_eq!(rec["height"], 450);

    // 3. POST /recognize-bytes (zero-disk raw PNG bytes + region query)
    let (st, rec_bytes) = http_unix_request(
        &sock_path,
        "POST",
        "/recognize-bytes?region=0.0,0.0,1.0,1.0",
        Some("image/png"),
        &img_bytes,
    );
    assert_eq!(st, 200, "rec_bytes={rec_bytes}");
    assert_eq!(rec_bytes["h_tables"].as_array().unwrap().len(), 1);

    // 4. Sandbox violation -> 403 Forbidden
    let bad_req = serde_json::json!({ "path": outside_img.to_str().unwrap() })
        .to_string()
        .into_bytes();
    let (st, err_json) = http_unix_request(
        &sock_path,
        "POST",
        "/recognize",
        Some("application/json"),
        &bad_req,
    );
    assert_eq!(st, 403, "expected 403 for outside root, got {err_json}");

    // 5. Decompression bomb -> 400 Bad Request
    let (st, bomb_json) = http_unix_request(
        &sock_path,
        "POST",
        "/recognize-bytes",
        Some("image/png"),
        &bomb_bytes,
    );
    assert_eq!(st, 400, "expected 400 for bomb, got {bomb_json}");
    assert!(bomb_json["error"]
        .as_str()
        .unwrap()
        .contains("DecompressionBombError"));

    // 6. GET /metrics
    let (st, metrics) = http_unix_request(&sock_path, "GET", "/metrics", None, &[]);
    assert_eq!(st, 200);
    assert_eq!(metrics["completed"], 2);
    assert_eq!(metrics["errors"], 1);
    assert_eq!(metrics["in_flight"], 0);
    assert_eq!(metrics["worker_threads"], 2);

    // 7. Send SIGTERM -> clean exit 0 & socket removed
    let pid = child.id().to_string();
    let kill_status = Command::new("kill")
        .args(["-TERM", &pid])
        .status()
        .expect("send SIGTERM");
    assert!(kill_status.success());

    let exit_status = child.wait().expect("wait for luna-ocrd");
    assert!(
        exit_status.success(),
        "expected clean exit 0 on SIGTERM, got {exit_status:?}"
    );
    assert!(
        !sock_path.exists(),
        "socket path should be unlinked on clean SIGTERM shutdown"
    );
}

#[test]
fn client_disconnect_mid_request_preserves_slot_and_in_flight_metric() {
    let root = project_root();
    let dylib = luna_ocrd::config::DaemonConfig::resolve_default_ort_dylib(&root);
    let models = luna_ocrd::config::DaemonConfig::resolve_default_models_dir(&root);
    if !dylib.is_file() || !models.join("ch_PP-OCRv4_det_infer.onnx").is_file() {
        eprintln!("Skipping disconnect regression test: ORT/models not found");
        return;
    }

    let tmp_dir = tempdir().unwrap();
    let sock_path = tmp_dir.path().join("disconnect-test.sock");
    let img_bytes = make_three_line_png(900, 450);

    let bin = env!("CARGO_BIN_EXE_luna-ocrd");
    let mut child = Command::new(bin)
        .arg("--socket")
        .arg(&sock_path)
        .arg("--base-dir")
        .arg(&root)
        .arg("--allowed-root")
        .arg(tmp_dir.path())
        .arg("--workers")
        .arg("1")
        .arg("--det-workers")
        .arg("1")
        .arg("--intra-threads")
        .arg("1")
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn luna-ocrd");

    let deadline = Instant::now() + Duration::from_secs(20);
    while !sock_path.exists() {
        assert!(Instant::now() < deadline, "luna-ocrd did not bind socket");
        std::thread::sleep(Duration::from_millis(50));
    }

    // Send a valid POST /recognize-bytes and abruptly disconnect 80ms into inference.
    {
        let mut stream = UnixStream::connect(&sock_path).expect("connect UDS");
        let req = format!(
            "POST /recognize-bytes HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nContent-Type: image/png\r\nContent-Length: {}\r\n\r\n",
            img_bytes.len()
        );
        stream.write_all(req.as_bytes()).unwrap();
        stream.write_all(&img_bytes).unwrap();
        stream.flush().unwrap();
        std::thread::sleep(Duration::from_millis(80));
        // Drop stream abruptly without reading response
    }

    // Immediately fire a second valid request on the single-worker daemon:
    // must wait for the first slot to return cleanly and respond HTTP 200 (never HTTP 500).
    let (st, rec) = http_unix_request(
        &sock_path,
        "POST",
        "/recognize-bytes",
        Some("image/png"),
        &img_bytes,
    );
    assert_eq!(st, 200, "second request after client disconnect failed: {rec}");
    assert_eq!(rec["h_tables"].as_array().unwrap().len(), 1);

    // Extreme near-1.0 region must clamp cleanly to a >=1px crop without panicking
    let (st_edge, rec_edge) = http_unix_request(
        &sock_path,
        "POST",
        "/recognize-bytes?region=0.999999,0.999999,1.0,1.0",
        Some("image/png"),
        &img_bytes,
    );
    assert_eq!(st_edge, 200, "edge region failed: {rec_edge}");

    // Verify in_flight returned cleanly to 0
    let (st_m, metrics) = http_unix_request(&sock_path, "GET", "/metrics", None, &[]);
    assert_eq!(st_m, 200);
    assert_eq!(metrics["in_flight"], 0, "in_flight leaked: {metrics}");
    assert_eq!(metrics["errors"], 0, "unexpected errors: {metrics}");

    let pid = child.id().to_string();
    assert!(Command::new("kill").args(["-TERM", &pid]).status().unwrap().success());
    assert!(child.wait().unwrap().success());
}
