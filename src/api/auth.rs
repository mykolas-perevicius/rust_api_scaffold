//! Optional bearer sessions. Only a digest of the random token reaches storage.
use super::{users::valid_name, ApiError};
use actix_web::{http::StatusCode, middleware::from_fn, web, HttpRequest, HttpResponse};
use argon2::{
    password_hash::{PasswordHash, PasswordHasher, PasswordVerifier, SaltString},
    Algorithm, Argon2, Params, Version,
};
use serde::Deserialize;
use sqlx::PgPool;
use tokio::sync::Semaphore;
use uuid::Uuid;

static HASH_SLOTS: Semaphore = Semaphore::const_new(2);
const INVALID: ApiError = ApiError(StatusCode::UNAUTHORIZED, "Invalid credentials or session");
const LIMITED: ApiError = ApiError(StatusCode::TOO_MANY_REQUESTS, "Try again later");
const FAILURE: ApiError = ApiError(
    StatusCode::INTERNAL_SERVER_ERROR,
    "Password processing failed",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Credentials {
    login: String,
    password: String,
}

impl Credentials {
    fn validate(&self) -> Result<(), ApiError> {
        if !valid_name(&self.login) {
            return Err(ApiError::bad(
                "Use 1 to 32 ASCII letters, digits, underscores or hyphens for login",
            ));
        }
        if !(15..=128).contains(&self.password.chars().count()) {
            return Err(ApiError::bad("Password must contain 15 to 128 characters"));
        }
        Ok(())
    }
}

// OWASP Password Storage Cheat Sheet, Argon2id minimum (19 MiB, t=2, p=1).
async fn password_work(
    permit: tokio::sync::SemaphorePermit<'static>,
    password: String,
    stored: Option<String>,
) -> Result<String, ApiError> {
    web::block(move || {
        let _permit = permit;
        let params = Params::new(19456, 2, 1, None).map_err(|_| FAILURE)?;
        let engine = Argon2::new(Algorithm::Argon2id, Version::V0x13, params);
        if let Some(hash) = stored {
            let parsed = PasswordHash::new(&hash).map_err(|_| FAILURE)?;
            engine
                .verify_password(password.as_bytes(), &parsed)
                .map_err(|_| INVALID)?;
            return Ok(hash);
        }
        let salt = SaltString::encode_b64(Uuid::new_v4().as_bytes()).map_err(|_| FAILURE)?;
        engine
            .hash_password(password.as_bytes(), &salt)
            .map(|v| v.to_string())
            .map_err(|_| FAILURE)
    })
    .await
    .map_err(|_| FAILURE)?
}

type Db = web::Data<PgPool>;
type Response = Result<HttpResponse, ApiError>;

async fn register(db: Db, body: web::Json<Credentials>) -> Response {
    body.validate()?;
    let Credentials { login, password } = body.into_inner();
    let permit = HASH_SLOTS.acquire().await.map_err(|_| FAILURE)?;
    let hash = password_work(permit, password, None).await?;
    let result = sqlx::query!(
        "INSERT INTO accounts(login,password_hash) VALUES ($1,$2) ON CONFLICT DO NOTHING",
        login,
        hash
    )
    .execute(db.get_ref())
    .await?;
    if result.rows_affected() == 0 {
        return Err(ApiError(StatusCode::CONFLICT, "Login unavailable"));
    }
    Ok(HttpResponse::Created().json(serde_json::json!({"status":"created"})))
}

async fn signin(db: Db, body: web::Json<Credentials>) -> Response {
    body.validate()?;
    let Credentials { login, password } = body.into_inner();
    let permit = HASH_SLOTS.acquire().await.map_err(|_| FAILURE)?;
    // Reserve an attempt before hashing, even for unknown accounts. Postgres
    // serializes contenders on the unique login, across all API replicas.
    let admitted = sqlx::query!(
        r#"
        INSERT INTO login_windows(login) VALUES($1)
        ON CONFLICT(login) DO UPDATE SET
          attempts = CASE WHEN login_windows.start_time <= now()-interval '1 minute'
                          THEN 1 ELSE login_windows.attempts+1 END,
          start_time = CASE WHEN login_windows.start_time <= now()-interval '1 minute'
                            THEN now() ELSE login_windows.start_time END
        WHERE login_windows.attempts < 5 OR login_windows.start_time <= now()-interval '1 minute'
        "#,
        login
    )
    .execute(db.get_ref())
    .await?;
    if admitted.rows_affected() == 0 {
        return Err(LIMITED);
    }
    let found = sqlx::query!(
        "SELECT id,password_hash FROM accounts WHERE login=$1",
        login
    )
    .fetch_optional(db.get_ref())
    .await?;
    let Some(account) = found else {
        password_work(permit, password, None).await?;
        return Err(INVALID);
    };
    password_work(permit, password, Some(account.password_hash)).await?;
    let token = format!("{}{}", Uuid::new_v4().simple(), Uuid::new_v4().simple());
    sqlx::query!(
        "INSERT INTO sessions(digest,account_id) VALUES(sha256($1),$2)",
        token.as_bytes(),
        account.id
    )
    .execute(db.get_ref())
    .await?;
    Ok(HttpResponse::Ok()
        .insert_header(("Cache-Control", "no-store"))
        .json(serde_json::json!({"token":token})))
}

pub(super) async fn owner(req: &HttpRequest, db: &PgPool) -> Result<Uuid, ApiError> {
    let token = req
        .headers()
        .get("authorization")
        .and_then(|h| h.to_str().ok())
        .and_then(|s| s.strip_prefix("Bearer "))
        .filter(|s| s.len() == 64)
        .ok_or(INVALID)?;
    sqlx::query_scalar!(
        "SELECT account_id FROM sessions WHERE digest=sha256($1) AND expires_at>now()",
        token.as_bytes()
    )
    .fetch_optional(db)
    .await?
    .ok_or(INVALID)
}

async fn revoke(req: HttpRequest, db: Db) -> Response {
    let id = owner(&req, &db).await?;
    sqlx::query!("DELETE FROM sessions WHERE account_id=$1", id)
        .execute(db.get_ref())
        .await?;
    Ok(HttpResponse::NoContent().finish())
}

pub fn routes(cfg: &mut web::ServiceConfig) {
    cfg.service(
        web::resource("/accounts")
            .wrap(from_fn(crate::deadline))
            .route(web::post().to(register))
            .default_service(web::to(super::unsupported)),
    )
    .service(
        web::resource("/sessions")
            .wrap(from_fn(crate::deadline))
            .route(web::post().to(signin))
            .route(web::delete().to(revoke))
            .default_service(web::to(super::unsupported)),
    );
}

pub fn describe(mut spec: serde_json::Value) -> serde_json::Value {
    use serde_json::json;
    let fragment: serde_json::Value = serde_json::from_str(include_str!("auth.json")).unwrap();
    spec["components"]["securitySchemes"] = json!({"session":{"type":"http","scheme":"bearer"}});
    spec["components"]["schemas"]["Credentials"] = fragment["credentials"].clone();
    let paths = spec["paths"].as_object_mut().unwrap();
    for (name, methods) in paths.iter_mut() {
        if name.starts_with("/users") {
            for op in methods.as_object_mut().unwrap().values_mut() {
                op["security"] = json!([{"session":[]}]);
                op["responses"]["401"] = json!({"$ref":"#/components/responses/Failure"});
            }
        }
    }
    paths.extend(fragment["paths"].as_object().unwrap().clone());
    spec
}
