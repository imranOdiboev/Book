data "archive_file" "event" {
  type        = "zip"
  source_file = "${path.module}/../functions/book_created/index.py"
  output_path = "${path.module}/.terraform/book-created.zip"
}

resource "yandex_function" "event" {
  name              = "${local.name}-book-created"
  runtime           = "python312"
  entrypoint        = "index.handler"
  memory            = 128
  execution_timeout = "5"
  user_hash         = data.archive_file.event.output_sha256

  content {
    zip_filename = data.archive_file.event.output_path
  }
}

resource "yandex_function_iam_binding" "invoke" {
  function_id = yandex_function.event.id
  role        = "serverless.functions.invoker"
  members     = ["serviceAccount:${yandex_iam_service_account.app.id}"]
}
