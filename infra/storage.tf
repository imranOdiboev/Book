# This account has access only to the project bucket. The VM account is separate.
resource "yandex_iam_service_account" "storage" {
  name = "${local.name}-storage"
}

resource "yandex_iam_service_account_static_access_key" "storage" {
  service_account_id = yandex_iam_service_account.storage.id
  description        = "BookShelf S3 client"
}

resource "yandex_storage_bucket" "covers" {
  folder_id     = var.folder_id
  bucket        = "${local.name}-covers"
  force_destroy = false

  anonymous_access_flags {
    read        = false
    list        = false
    config_read = false
  }
}

resource "yandex_storage_bucket_iam_binding" "covers" {
  bucket  = yandex_storage_bucket.covers.bucket
  role    = "storage.editor"
  members = ["serviceAccount:${yandex_iam_service_account.storage.id}"]
}
