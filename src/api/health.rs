use super::ApiError;
use actix_web::{web, HttpResponse};
use sqlx::PgPool;

pub async fn live() -> HttpResponse {
    HttpResponse::Ok().json(serde_json::json!({"status":"ok"}))
}

pub async fn ready(pool: web::Data<PgPool>) -> Result<HttpResponse, ApiError> {
    actix_web::rt::time::timeout(
        std::time::Duration::from_secs(2),
        sqlx::query!("SELECT 1 AS probe").fetch_one(pool.get_ref()),
    )
    .await
    .map_err(|_| {
        tracing::error!("Readiness query timed out");
        ApiError::unavailable()
    })?
    .map_err(|err| {
        crate::db::failure("readiness", &err);
        ApiError::unavailable()
    })?;
    Ok(live().await)
}
