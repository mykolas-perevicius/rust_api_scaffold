mod api;
mod config;
mod db;
#[cfg(feature = "jobs")]
mod jobs;
mod metrics;

use actix_web::{
    body::MessageBody,
    dev::{ServiceRequest, ServiceResponse},
    http::{header, StatusCode},
    middleware::{from_fn, Next},
    web, App, HttpServer, ResponseError,
};
use std::time::{Duration, Instant};
use uuid::Uuid;

async fn deadline(
    req: ServiceRequest,
    next: Next<impl MessageBody + 'static>,
) -> Result<ServiceResponse, actix_web::Error> {
    let original = req.request().clone();
    let response = match actix_web::rt::time::timeout(Duration::from_secs(5), next.call(req)).await
    {
        Ok(Ok(res)) => res.map_into_boxed_body(),
        Ok(Err(_)) => ServiceResponse::new(
            original,
            api::ApiError(StatusCode::INTERNAL_SERVER_ERROR, "Internal server error")
                .error_response(),
        ),
        Err(_) => ServiceResponse::new(
            original,
            api::ApiError(StatusCode::GATEWAY_TIMEOUT, "Request timed out").error_response(),
        ),
    };
    Ok(response)
}

async fn request(
    req: ServiceRequest,
    next: Next<impl MessageBody + 'static>,
) -> Result<ServiceResponse<impl MessageBody>, actix_web::Error> {
    let start = Instant::now();
    let id = Uuid::new_v4().to_string();
    let mut response = next.call(req).await?;
    metrics::record(response.status().as_u16());
    response.headers_mut().insert(
        header::HeaderName::from_static("x-request-id"),
        header::HeaderValue::from_str(&id).unwrap(),
    );
    tracing::info!(
        request_id = %id,
        route = response.request().match_pattern().as_deref().unwrap_or("unknown"),
        status = response.status().as_u16(),
        elapsed_ms = start.elapsed().as_millis() as u64,
        "request"
    );
    Ok(response)
}

#[actix_web::main]
async fn main() -> std::io::Result<()> {
    use tracing_subscriber::prelude::*;
    tracing_subscriber::registry()
        .with(
            tracing_subscriber::filter::Targets::new()
                .with_target(env!("CARGO_CRATE_NAME"), tracing::Level::INFO),
        )
        .with(tracing_subscriber::fmt::layer().json())
        .init();
    let config = config::Config::from_env().map_err(std::io::Error::other)?;
    let pool = db::init_pool(config.database)
        .await
        .map_err(std::io::Error::other)?;
    let state = web::Data::new(pool.clone());
    let server = HttpServer::new(move || {
        App::new()
            .app_data(state.clone())
            .wrap(from_fn(request))
            .configure(api::routes)
    })
    .client_request_timeout(Duration::from_secs(5))
    .shutdown_timeout(8)
    .bind((config.host, config.port))?
    .run();
    #[cfg(feature = "jobs")]
    let worker = actix_web::rt::spawn(jobs::worker(pool.clone()));
    let result = server.await;
    #[cfg(feature = "jobs")]
    worker.abort();
    pool.close().await;
    result
}
