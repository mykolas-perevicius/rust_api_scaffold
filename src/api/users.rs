use super::ApiError;
use actix_web::{web, HttpRequest, HttpResponse};
use serde::{Deserialize, Serialize};
use sqlx::PgPool;
use uuid::Uuid;

#[derive(Serialize)]
struct User {
    id: Uuid,
    username: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    username: String,
}
pub(super) fn valid_name(name: &str) -> bool {
    (1..=32).contains(&name.len())
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

impl Input {
    fn validate(&self) -> Result<(), ApiError> {
        if !valid_name(&self.username) {
            return Err(ApiError::bad(
                "Use 1 to 32 ASCII letters, digits, underscores or hyphens for username",
            ));
        }
        Ok(())
    }
}

#[derive(Deserialize, Default)]
#[serde(default, deny_unknown_fields)]
struct Page {
    limit: Option<u32>,
    after: i64,
}

type Response = Result<HttpResponse, ApiError>;
type Db = web::Data<PgPool>;

#[cfg(feature = "auth")]
use super::auth::owner;

#[cfg(not(feature = "auth"))]
async fn owner(_: &HttpRequest, _: &PgPool) -> Result<Uuid, ApiError> {
    Ok(Uuid::nil())
}

#[derive(Serialize)]
struct Entry {
    id: Uuid,
    username: String,
    cursor: i64,
}

async fn list(req: HttpRequest, db: Db, page: web::Query<Page>) -> Response {
    let owner = owner(&req, &db).await?;
    let limit = page.limit.unwrap_or(20);
    if !(1..=100).contains(&limit) || page.after < 0 {
        return Err(ApiError::bad(
            "Use limit 1 to 100 and a nonnegative after cursor",
        ));
    }
    let users = sqlx::query_as!(
        Entry,
        "SELECT id, username, cursor FROM users WHERE owner_id=$1 AND cursor>$2 ORDER BY cursor LIMIT $3",
        owner, page.after, i64::from(limit)
    )
    .fetch_all(db.get_ref()).await?;
    Ok(HttpResponse::Ok().json(users))
}

fn created(user: User) -> HttpResponse {
    HttpResponse::Created()
        .insert_header(("Location", format!("/users/{}", user.id)))
        .json(user)
}

async fn create(req: HttpRequest, db: Db, input: web::Json<Input>) -> Response {
    let owner = owner(&req, &db).await?;
    input.validate()?;
    let key = req
        .headers()
        .get("idempotency-key")
        .map(|value| {
            value
                .to_str()
                .ok()
                .and_then(|v| v.parse::<Uuid>().ok())
                .ok_or_else(|| ApiError::bad("Idempotency-Key must be a UUID"))
        })
        .transpose()?;
    let id = Uuid::new_v4();
    let mut tx = db.begin().await?;
    if let Some(key) = key {
        // A competing insert waits for the first transaction to commit or roll back.
        let claimed = sqlx::query!(
                "INSERT INTO creation_keys(owner_id,request_key,user_id,username) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING",
                owner, key, id, input.username
            )
            .execute(&mut *tx).await?;
        if claimed.rows_affected() == 0 {
            let previous = sqlx::query_as!(
                    User,
                    "SELECT user_id AS id, username FROM creation_keys WHERE owner_id=$1 AND request_key=$2",
                    owner, key
                )
                .fetch_one(&mut *tx).await?;
            tx.commit().await?;
            if previous.username != input.username {
                return Err(ApiError(
                    actix_web::http::StatusCode::CONFLICT,
                    "Key used for a different request",
                ));
            }
            return Ok(created(previous));
        }
    }
    let user = sqlx::query_as!(
        User,
        "INSERT INTO users(id,owner_id,username) VALUES($1,$2,$3) RETURNING id,username",
        id,
        owner,
        input.username
    )
    .fetch_one(&mut *tx)
    .await?;
    #[cfg(feature = "jobs")]
    crate::jobs::enqueue(&mut tx, id).await?;
    tx.commit().await?;
    Ok(created(user))
}

async fn read(req: HttpRequest, db: Db, id: web::Path<Uuid>) -> Response {
    let owner = owner(&req, &db).await?;
    let user = sqlx::query_as!(
        User,
        "SELECT id, username FROM users WHERE id=$1 AND owner_id=$2",
        *id,
        owner
    )
    .fetch_one(db.get_ref())
    .await?;
    Ok(HttpResponse::Ok().json(user))
}

async fn update(
    req: HttpRequest,
    db: Db,
    id: web::Path<Uuid>,
    input: web::Json<Input>,
) -> Response {
    let owner = owner(&req, &db).await?;
    let mut tx = db.begin().await?;
    input.validate()?;
    let user = sqlx::query_as!(
        User,
        "UPDATE users SET username=$1 WHERE id=$2 AND owner_id=$3 RETURNING id, username",
        input.username,
        *id,
        owner
    )
    .fetch_one(&mut *tx)
    .await?;
    tx.commit().await?;
    Ok(HttpResponse::Ok().json(user))
}

async fn delete(req: HttpRequest, db: Db, id: web::Path<Uuid>) -> Response {
    let owner = owner(&req, &db).await?;
    let mut tx = db.begin().await?;
    sqlx::query!(
        "DELETE FROM users WHERE id=$1 AND owner_id=$2 RETURNING id",
        *id,
        owner
    )
    .fetch_one(&mut *tx)
    .await?;
    tx.commit().await?;
    Ok(HttpResponse::NoContent().finish())
}

pub fn register(cfg: &mut web::ServiceConfig) {
    use super::unsupported;
    use actix_web::middleware::from_fn;
    cfg.service(
        web::resource("/users")
            .wrap(from_fn(crate::deadline))
            .route(web::get().to(list))
            .route(web::post().to(create))
            .default_service(web::to(unsupported)),
    )
    .service(
        web::resource("/users/{id}")
            .wrap(from_fn(crate::deadline))
            .route(web::get().to(read))
            .route(web::put().to(update))
            .route(web::delete().to(delete))
            .default_service(web::to(unsupported)),
    );
}

#[test]
fn username_boundaries() {
    for (name, valid) in [
        ("a".repeat(32), true),
        ("Z_0-".into(), true),
        ("a".repeat(33), false),
        ("".into(), false),
        ("two words".into(), false),
        ("é".into(), false),
    ] {
        assert_eq!(Input { username: name }.validate().is_ok(), valid);
    }
}

#[cfg(test)]
proptest::proptest! {
    #[test]
    fn accepts_exactly_the_documented_names(name in proptest::prop_oneof![".{0,50}", "[a-zA-Z0-9_-]{0,45}"]) {
        let alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-";
        let allowed=(1..=32).contains(&name.chars().count()) && name.chars().all(|ch|alphabet.contains(ch));
        proptest::prop_assert_eq!(valid_name(&name),allowed);
    }
}
