resource "yandex_iam_service_account" "app" {
  name = "${local.name}-vm"
}

resource "random_password" "admin" {
  length  = 24
  special = false
}

resource "random_password" "session" {
  length  = 64
  special = false
}

resource "yandex_lockbox_secret" "app" {
  name = "${local.name}-env"
}

resource "yandex_lockbox_secret_iam_binding" "read" {
  secret_id = yandex_lockbox_secret.app.id
  role      = "lockbox.payloadViewer"
  members   = ["serviceAccount:${yandex_iam_service_account.app.id}"]
}

locals {
  db_host = "c-${yandex_mdb_postgresql_cluster.main.id}.rw.mdb.yandexcloud.net"
  db_url  = "postgresql+psycopg://${yandex_mdb_postgresql_user.app.name}:${random_password.db.result}@${local.db_host}:6432/${yandex_mdb_postgresql_database.app.name}?sslmode=verify-full&sslrootcert=/etc/bookshelf/ca.pem"
}

resource "yandex_lockbox_secret_version" "app" {
  secret_id = yandex_lockbox_secret.app.id
  entries {
    key        = "SECRET_KEY"
    text_value = random_password.session.result
  }
  entries {
    key        = "ADMIN_PASSWORD"
    text_value = random_password.admin.result
  }
  entries {
    key        = "DATABASE_URL"
    text_value = local.db_url
  }
  entries {
    key        = "S3_ACCESS_KEY"
    text_value = yandex_iam_service_account_static_access_key.storage.access_key
  }
  entries {
    key        = "S3_SECRET_KEY"
    text_value = yandex_iam_service_account_static_access_key.storage.secret_key
  }
}
