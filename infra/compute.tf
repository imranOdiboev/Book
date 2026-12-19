data "yandex_compute_image" "ubuntu" {
  family    = "ubuntu-2404-lts"
  folder_id = "standard-images"
}

locals {
  user_data = {
    for key in keys(local.zones) : key => replace(templatefile("${path.module}/bootstrap.sh.tftpl", {
      registry_image = var.registry_image
      app_commit     = var.app_commit
      folder_id      = var.folder_id
      node           = "${local.name}-${key}"
      project        = local.name
      bucket         = yandex_storage_bucket.covers.bucket
      function_id    = yandex_function.event.id
      secret_id      = yandex_lockbox_secret.app.id
      secure         = var.tls == null ? "0" : "1"
      seed           = var.seed_demo ? "1" : "0"
    }), "\r\n", "\n")
  }
}

# Only grant pull permissions for a prebuilt release in the dedicated project folder.
resource "yandex_resourcemanager_folder_iam_member" "pull" {
  count     = var.registry_image != "" ? 1 : 0
  folder_id = var.folder_id
  role      = "container-registry.images.puller"
  member    = "serviceAccount:${yandex_iam_service_account.app.id}"
}

# cloud-init runs once. Rebuild the guests if their startup data or secrets change.
resource "terraform_data" "release" {
  triggers_replace = [
    sha256(jsonencode(local.user_data)),
    yandex_lockbox_secret_version.app.id,
  ]
}

resource "yandex_compute_instance" "app" {
  for_each           = local.zones
  name               = "${local.name}-${each.key}"
  zone               = each.value
  platform_id        = "standard-v3"
  service_account_id = yandex_iam_service_account.app.id

  resources {
    cores  = 2
    memory = 2
  }
  boot_disk {
    initialize_params {
      image_id = data.yandex_compute_image.ubuntu.id
      size     = 20
      type     = "network-ssd"
    }
  }
  network_interface {
    subnet_id          = yandex_vpc_subnet.app[each.key].id
    security_group_ids = [yandex_vpc_security_group.app.id]
    nat                = false
  }
  metadata_options {
    gce_http_endpoint = 1
    gce_http_token    = 1
  }
  metadata = {
    user-data = "#cloud-config\n${yamlencode({
      write_files = [{
        path        = "/usr/local/sbin/bookshelf-bootstrap"
        permissions = "0700"
        content     = local.user_data[each.key]
      }]
      runcmd = [["/usr/local/sbin/bookshelf-bootstrap"]]
    })}"
  }

  lifecycle {
    replace_triggered_by = [terraform_data.release]
  }
  depends_on = [
    yandex_lockbox_secret_iam_binding.read,
    yandex_lockbox_secret_version.app,
    yandex_function_iam_binding.invoke,
    yandex_storage_bucket_iam_binding.covers,
    yandex_resourcemanager_folder_iam_member.metrics,
    yandex_resourcemanager_folder_iam_member.pull,
  ]
}
