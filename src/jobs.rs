//! A database-only job. The claim, effect and acknowledgement share a transaction.
use sqlx::{PgPool, Postgres, Transaction};
use std::time::Duration;
use uuid::Uuid;

pub async fn enqueue(tx: &mut Transaction<'_, Postgres>, user: Uuid) -> Result<(), sqlx::Error> {
    sqlx::query!("INSERT INTO jobs(user_id) VALUES($1)", user)
        .execute(&mut **tx)
        .await?;
    Ok(())
}

async fn process(pool: &PgPool) -> Result<bool, sqlx::Error> {
    let mut tx = pool.begin().await?;
    let job = sqlx::query_scalar!(
        "SELECT id FROM jobs WHERE finished_at IS NULL ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED"
    )
    .fetch_optional(&mut *tx)
    .await?;
    if let Some(id) = job {
        sqlx::query!("INSERT INTO job_receipts(job_id) VALUES($1)", id)
            .execute(&mut *tx)
            .await?;
        sqlx::query!("UPDATE jobs SET finished_at=now() WHERE id=$1", id)
            .execute(&mut *tx)
            .await?;
    }
    tx.commit().await?;
    Ok(job.is_some())
}

pub async fn worker(pool: PgPool) {
    while !pool.is_closed() {
        match process(&pool).await {
            Ok(true) => continue,
            Ok(false) => (),
            Err(_) => crate::metrics::job_error(),
        }
        actix_web::rt::time::sleep(Duration::from_millis(250)).await;
    }
}
