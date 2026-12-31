//! A database-only job. The claim, effect and acknowledgement share a transaction.
use sqlx::{Acquire, PgPool, Postgres, Transaction};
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
        "SELECT id FROM jobs WHERE finished_at IS NULL AND dead_at IS NULL AND run_after <= now() ORDER BY run_after,id LIMIT 1 FOR UPDATE SKIP LOCKED"
    )
    .fetch_optional(&mut *tx)
    .await?;
    if let Some(id) = job {
        // Roll back the effect on failure while retaining the outer row lock.
        let mut effect = tx.begin().await?;
        match deliver(&mut effect, id).await {
            Ok(()) => effect.commit().await?,
            Err(err) => {
                crate::metrics::job_error();
                crate::db::failure("job", &err);
                effect.rollback().await?;
                sqlx::query!(
                    "UPDATE jobs SET attempts=attempts+1,
                   run_after=clock_timestamp()+interval '1 second' * (1 << attempts),
                   dead_at=CASE WHEN attempts>=2 THEN clock_timestamp() END
               WHERE id=$1",
                    id
                )
                .execute(&mut *tx)
                .await?;
            }
        }
    }
    tx.commit().await?;
    Ok(job.is_some())
}

async fn deliver(tx: &mut Transaction<'_, Postgres>, id: i64) -> Result<(), sqlx::Error> {
    sqlx::query!("INSERT INTO job_receipts(job_id) VALUES($1)", id)
        .execute(&mut **tx)
        .await?;
    sqlx::query!("UPDATE jobs SET finished_at=now() WHERE id=$1", id)
        .execute(&mut **tx)
        .await?;
    Ok(())
}

pub async fn worker(pool: PgPool) {
    while !pool.is_closed() {
        match process(&pool).await {
            Ok(true) => continue,
            Ok(false) => (),
            Err(err) => {
                crate::db::failure("worker", &err);
                crate::metrics::job_error();
            }
        }
        actix_web::rt::time::sleep(Duration::from_millis(250)).await;
    }
}
