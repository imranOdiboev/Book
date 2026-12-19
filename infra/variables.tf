variable "cloud_id" {
  type        = string
  description = "Идентификатор облака Yandex Cloud."
}

variable "folder_id" {
  type        = string
  description = "Идентификатор каталога для стенда."
  validation {
    condition     = can(regex("^[a-z0-9]+$", var.folder_id))
    error_message = "Укажите ID каталога, не его имя."
  }
}

variable "app_commit" {
  type        = string
  description = "Полный SHA опубликованного коммита imranOdiboev/Book для обеих ВМ."
  validation {
    condition     = can(regex("^[0-9a-f]{40}$", var.app_commit))
    error_message = "Укажите 40 символов из git rev-parse HEAD."
  }
}

variable "registry_image" {
  type        = string
  description = "Необязательный образ по digest из Container Registry в выделенном каталоге проекта."
  default     = ""
  validation {
    condition     = var.registry_image == "" || can(regex("^cr\\.yandex/[a-z0-9]+/bookshelf@sha256:[0-9a-f]{64}$", var.registry_image))
    error_message = "Укажите полный адрес cr.yandex/<registry_id>/bookshelf@sha256:<digest> из файла release.tfvars."
  }
}

variable "allowed_cidr" {
  type        = string
  description = "Клиенты ALB, например ваш внешний IPv4 с маской /32."
  validation {
    condition     = can(cidrnetmask(var.allowed_cidr))
    error_message = "Нужна IPv4-сеть в формате CIDR."
  }
}

variable "tls" {
  type = object({
    domain         = string
    certificate_id = string
  })
  default     = null
  description = "Домен и ID выпущенного сертификата Certificate Manager. Без них доступен только учебный HTTP."
}

variable "seed_demo" {
  type        = bool
  default     = true
  description = "Загрузить демо-книги при инициализации базы."
}

locals {
  zones = {
    a = "ru-central1-a"
    b = "ru-central1-b"
  }
  name = "bookshelf-${random_id.suffix.hex}"
  port = var.tls == null ? 80 : 443
}

resource "random_id" "suffix" {
  byte_length = 5
}
