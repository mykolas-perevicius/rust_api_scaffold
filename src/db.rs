use actix_web::rt::time::timeout;
use sqlx::{
    migrate::MigrateError,
    postgres::{PgConnectOptions, PgPoolOptions},
    Connection, PgConnection, PgPool,
};
use std::time::Duration;

// Never format a driver error. Its detail can contain the whole failing row.
pub fn failure(operation: &'static str, err: &sqlx::Error) {
    let db = err.as_database_error();
    let sqlstate = db.and_then(|e| e.code());
    let constraint = db.and_then(|e| e.constraint());
    tracing::error!(
        operation,
        sqlstate = sqlstate.as_deref(),
        constraint,
        "Database failure"
    );
}

const CONNECT: &str =
    "Cannot connect to Postgres. Check DATABASE_URL, credentials and server availability";
const CONNECT_LIMIT: Duration = Duration::from_secs(2);

pub async fn init_pool(options: PgConnectOptions) -> Result<PgPool, &'static str> {
    // Never return a migration connection with its longer limit to the request pool.
    let migration_options = options.clone().options([("statement_timeout", "30s")]);
    let mut conn = timeout(
        CONNECT_LIMIT,
        PgConnection::connect_with(&migration_options),
    )
    .await
    .map_err(|_| {
        tracing::error!("Postgres connection timed out");
        CONNECT
    })?
    .map_err(|err| {
        failure("connect", &err);
        CONNECT
    })?;
    timeout(Duration::from_secs(30), sqlx::migrate!().run(&mut conn))
        .await
        .map_err(|_| {
            tracing::error!("Postgres migration timed out");
            "Postgres migration timed out"
        })?
        .map_err(|err| {
            match &err {
                MigrateError::Execute(e) | MigrateError::ExecuteMigration(e, _) => {
                    failure("migration", e)
                }
                _ => tracing::error!("Migration history check failed"),
            }
            "Migration failed. Check schema permissions and migration history"
        })?;
    drop(conn);
    PgPoolOptions::new()
        .max_connections(8)
        .acquire_timeout(CONNECT_LIMIT)
        .connect_with(options.options([("statement_timeout", "4s")]))
        .await
        .map_err(|err| {
            failure("pool", &err);
            CONNECT
        })
}
