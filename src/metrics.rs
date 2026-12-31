//! Prometheus text format. Never use request-derived strings as labels.
use actix_web::{web, HttpResponse};
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};

static COUNTS: [AtomicU64; 6] = [const { AtomicU64::new(0) }; 6];
static JOB_ERRORS: AtomicU64 = AtomicU64::new(0);

pub fn record(status: u16) {
    COUNTS[usize::from(status / 100).min(5)].fetch_add(1, Relaxed);
}

#[cfg(feature = "jobs")]
pub fn job_error() {
    JOB_ERRORS.fetch_add(1, Relaxed);
}

pub async fn scrape(pool: web::Data<sqlx::PgPool>) -> HttpResponse {
    let mut body = String::from("# TYPE http_requests_total counter\n");
    for (class, count) in COUNTS.iter().enumerate().skip(1) {
        body.push_str(&format!(
            "http_requests_total{{class=\"{class}xx\"}} {}\n",
            count.load(Relaxed)
        ));
    }
    body.push_str(&format!(
        "# TYPE db_pool_connections gauge\ndb_pool_connections {}\n\
         # TYPE db_pool_idle gauge\ndb_pool_idle {}\n\
         # TYPE job_errors_total counter\njob_errors_total {}\n",
        pool.size(),
        pool.num_idle(),
        JOB_ERRORS.load(Relaxed)
    ));
    HttpResponse::Ok()
        .content_type("text/plain; version=0.0.4; charset=utf-8")
        .body(body)
}
