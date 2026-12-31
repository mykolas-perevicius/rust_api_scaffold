use sqlx::PgPool;

#[actix_web::test]
#[ignore = "tests/service.py supplies a dedicated empty database"]
async fn upgrade_old_rows() -> Result<(), sqlx::Error> {
    let pool = PgPool::connect(&std::env::var("UPGRADE_DATABASE_URL").unwrap()).await?;
    let migrations = sqlx::migrate!();
    migrations.run_to(1, &pool).await?;
    // This statement deliberately targets the historical schema.
    sqlx::raw_sql(
        "INSERT INTO users(id,username) VALUES('00000000-0000-4000-8000-000000000001','legacy')",
    )
    .execute(&pool)
    .await?;
    for migration in migrations.iter().skip(1) {
        migrations.run_to(migration.version, &pool).await?;
        let row = sqlx::query_scalar::<_, String>(
            "SELECT username FROM users WHERE id='00000000-0000-4000-8000-000000000001'",
        )
        .fetch_one(&pool)
        .await?;
        assert_eq!(row, "legacy");
    }
    migrations.run(&pool).await?;
    assert!(
        sqlx::query_scalar::<_, i64>(
            "SELECT cursor FROM users WHERE owner_id='00000000-0000-0000-0000-000000000000'"
        )
        .fetch_one(&pool)
        .await?
            > 0
    );
    Ok(())
}
