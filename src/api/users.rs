use super::ApiError;
use actix_web::{web, HttpResponse};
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
impl Input {
    fn validate(&self) -> Result<(), ApiError> {
        let name = &self.username;
        if !(1..=32).contains(&name.len())
            || !name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        {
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
    offset: u32,
}

type Response = Result<HttpResponse, ApiError>;
type Db = web::Data<PgPool>;

async fn list(db: Db, page: web::Query<Page>) -> Response {
    let limit = page.limit.unwrap_or(20);
    if !(1..=100).contains(&limit) {
        return Err(ApiError::bad("limit must be between 1 and 100"));
    }
    let users = sqlx::query_as!(
        User,
        "SELECT id, username FROM users ORDER BY id LIMIT $1 OFFSET $2",
        i64::from(limit),
        i64::from(page.offset)
    )
    .fetch_all(db.get_ref())
    .await?;
    Ok(HttpResponse::Ok().json(users))
}

async fn create(db: Db, input: web::Json<Input>) -> Response {
    input.validate()?;
    let user = sqlx::query_as!(
        User,
        "INSERT INTO users (username) VALUES ($1) RETURNING id, username",
        input.username
    )
    .fetch_one(db.get_ref())
    .await?;
    Ok(HttpResponse::Created()
        .insert_header(("Location", format!("/users/{}", user.id)))
        .json(user))
}

async fn read(db: Db, id: web::Path<Uuid>) -> Response {
    let user = sqlx::query_as!(User, "SELECT id, username FROM users WHERE id = $1", *id)
        .fetch_one(db.get_ref())
        .await?;
    Ok(HttpResponse::Ok().json(user))
}

async fn update(db: Db, id: web::Path<Uuid>, input: web::Json<Input>) -> Response {
    input.validate()?;
    let user = sqlx::query_as!(
        User,
        "UPDATE users SET username = $1 WHERE id = $2 RETURNING id, username",
        input.username,
        *id
    )
    .fetch_one(db.get_ref())
    .await?;
    Ok(HttpResponse::Ok().json(user))
}

async fn delete(db: Db, id: web::Path<Uuid>) -> Response {
    sqlx::query!("DELETE FROM users WHERE id = $1 RETURNING id", *id)
        .fetch_one(db.get_ref())
        .await?;
    Ok(HttpResponse::NoContent().finish())
}

pub fn register(cfg: &mut web::ServiceConfig) {
    use actix_web::middleware::from_fn;
    let unsupported = || async {
        use actix_web::{http::StatusCode, ResponseError};
        ApiError(StatusCode::METHOD_NOT_ALLOWED, "Method not allowed").error_response()
    };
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
