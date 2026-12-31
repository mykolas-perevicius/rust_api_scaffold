#[cfg(feature = "auth")]
mod auth;
mod health;
mod users;
use actix_web::{http::StatusCode as Status, web, HttpResponse, ResponseError};
use std::fmt;

#[derive(Debug)]
pub struct ApiError(pub Status, pub &'static str);
impl ApiError {
    fn bad(message: &'static str) -> Self {
        Self(Status::BAD_REQUEST, message)
    }
    fn unavailable() -> Self {
        Self(Status::SERVICE_UNAVAILABLE, "Database unavailable")
    }
}
impl fmt::Display for ApiError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.1)
    }
}
impl ResponseError for ApiError {
    fn status_code(&self) -> Status {
        self.0
    }
    fn error_response(&self) -> HttpResponse {
        HttpResponse::build(self.0)
            .json(serde_json::json!({"error":{"code":self.0.as_u16(),"message":self.1}}))
    }
}
impl From<sqlx::Error> for ApiError {
    fn from(err: sqlx::Error) -> Self {
        use sqlx::Error::*;
        if !matches!(err, RowNotFound) {
            crate::db::failure("request", &err);
        }
        match err {
            Database(e) if e.code().as_deref() == Some("57014") => {
                Self(Status::GATEWAY_TIMEOUT, "Request timed out")
            }
            RowNotFound => Self(Status::NOT_FOUND, "User not found"),
            Database(e) if e.is_unique_violation() => {
                Self(Status::CONFLICT, "Username already taken")
            }
            Database(e)
                if e.code()
                    .is_some_and(|c| c.starts_with("08") || c.starts_with("57P")) =>
            {
                Self::unavailable()
            }
            Io(_) | PoolTimedOut | PoolClosed | Tls(_) => Self::unavailable(),
            _ => Self(Status::INTERNAL_SERVER_ERROR, "Internal server error"),
        }
    }
}
async fn unsupported() -> HttpResponse {
    ApiError(Status::METHOD_NOT_ALLOWED, "Method not allowed").error_response()
}
pub fn routes(cfg: &mut web::ServiceConfig) {
    #[cfg(feature = "auth")]
    cfg.configure(auth::routes);
    cfg.route("/metrics", web::get().to(crate::metrics::scrape));
    cfg.app_data(
        web::JsonConfig::default()
            .limit(8192)
            .error_handler(|err, _| {
                let status = err.status_code();
                match status {
                    Status::PAYLOAD_TOO_LARGE => ApiError(status, "JSON body exceeds 8192 bytes"),
                    _ if matches!(err, actix_web::error::JsonPayloadError::ContentType) => {
                        ApiError(Status::UNSUPPORTED_MEDIA_TYPE, "Expected application/json")
                    }
                    _ => ApiError::bad(
                        "Invalid JSON or unexpected fields. See the request schema at /docs",
                    ),
                }
                .into()
            }),
    )
    .app_data(
        web::PathConfig::default().error_handler(|_, _| ApiError::bad("id must be a UUID").into()),
    )
    .app_data(web::QueryConfig::default().error_handler(|_, _| {
        ApiError::bad("Use unsigned integers for limit and after only").into()
    }))
    .route("/health", web::get().to(health::live))
    .route("/ready", web::get().to(health::ready))
    .route(
        "/docs",
        web::get().to(|| async {
            HttpResponse::Ok()
                .content_type("text/html; charset=utf-8")
                .body(include_str!("docs.html"))
        }),
    )
    .route(
        "/openapi.json",
        web::get().to(|| async {
            let spec: serde_json::Value =
                serde_json::from_str(include_str!("openapi.json")).unwrap();
            #[cfg(feature = "auth")]
            let spec = auth::describe(spec);
            HttpResponse::Ok().json(spec)
        }),
    )
    .configure(users::register)
    .default_service(web::to(|| async {
        ApiError(Status::NOT_FOUND, "Route not found").error_response()
    }));
}
