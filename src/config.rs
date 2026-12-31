use sqlx::{postgres::PgConnectOptions, ConnectOptions};
use std::env;

pub struct Config {
    pub database: PgConnectOptions,
    pub port: u16,
    pub host: std::net::IpAddr,
}

impl Config {
    pub fn from_env() -> Result<Self, &'static str> {
        let url = env::var("DATABASE_URL").map_err(|_| "DATABASE_URL is required")?;
        let invalid = "DATABASE_URL must be a valid postgres:// or postgresql:// URL";
        let address = url
            .strip_prefix("postgres://")
            .or_else(|| url.strip_prefix("postgresql://"))
            .ok_or(invalid)?;
        if address.is_empty()
            || address.starts_with(['/', '?', '#'])
            || address.contains(char::is_whitespace)
        {
            return Err(invalid);
        }
        let database = url
            .parse::<PgConnectOptions>()
            .map_err(|_| invalid)?
            .disable_statement_logging();
        if database.get_port() == 0 {
            return Err(invalid);
        }
        let host = match env::var("SERVER_HOST") {
            Err(env::VarError::NotPresent) => std::net::Ipv4Addr::LOCALHOST.into(),
            value => value
                .ok()
                .and_then(|v| v.parse().ok())
                .ok_or("SERVER_HOST must be an IP address")?,
        };
        let port = match env::var("SERVER_PORT") {
            Err(env::VarError::NotPresent) => 8080,
            value => value
                .ok()
                .and_then(|v| v.parse().ok())
                .filter(|p| *p != 0)
                .ok_or("SERVER_PORT must be an integer from 1 to 65535")?,
        };
        Ok(Self {
            database,
            port,
            host,
        })
    }
}
