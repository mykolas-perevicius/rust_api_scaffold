use sqlx::{
    postgres::{PgConnectOptions, PgPoolOptions},
    PgPool,
};
use std::time::Duration;

pub async fn init_pool(options: PgConnectOptions) -> Result<PgPool, &'static str> {
    let pool = PgPoolOptions::new()
        .max_connections(8)
        .acquire_timeout(Duration::from_secs(2))
        .connect_with(options)
        .await
        .map_err(|_| {
            "Cannot connect to Postgres. Check DATABASE_URL, credentials and server availability"
        })?;
    actix_web::rt::time::timeout(Duration::from_secs(30), sqlx::migrate!().run(&pool))
        .await
        .map_err(|_| "Postgres migration timed out")?
        .map_err(|_| "Migration failed. Check schema permissions and migration history")?;
    Ok(pool)
}
