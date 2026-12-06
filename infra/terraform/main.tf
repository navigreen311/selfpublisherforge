# =============================================================================
# Terraform Main — Provider config, backend, and data sources
# =============================================================================

terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.40"
    }
  }

  # Partial backend: every environment has its own state object, chosen at
  # init time with a backend config file, never a shared key. Staging and
  # production used to share "infra/terraform.tfstate", so a plan for one
  # environment proposed replacing the other's resources.
  #
  #   terraform init -reconfigure -backend-config=backends/staging.s3.tfbackend
  #   terraform init -reconfigure -backend-config=backends/production.s3.tfbackend
  #
  # Why backend files and not workspaces: a workspace is hidden local state
  # (the selected workspace is not visible in the command that applies), all
  # workspaces must live in one bucket with one set of credentials, and a
  # forgotten `terraform workspace select` applies production variables to
  # staging state or the reverse. A backend file names the environment in the
  # init command, can point at a different bucket or account per environment,
  # and the files themselves are reviewed in git. The one-time migration from
  # the old shared key is in environments/README.md ("State per environment").
  backend "s3" {}
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = "selfpublisherforge"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}

# -----------------------------------------------------------------------------
# Data Sources
# -----------------------------------------------------------------------------
data "aws_caller_identity" "current" {}

locals {
  # Short prefix for resources whose names AWS caps below what
  # "<project_name>-<environment>-..." needs (ALB and target groups: 32,
  # OpenSearch domains: 28).
  short_name = "spf-${var.environment}"
}
data "aws_region" "current" {}

data "aws_availability_zones" "available" {
  state = "available"
}

# -----------------------------------------------------------------------------
# ECR Repositories
# -----------------------------------------------------------------------------
# One registry serves every environment: both deploy workflows push to
# <AWS_ACCOUNT_ID>.dkr.ecr/selfpublisherforge-{api,frontend} with
# environment-prefixed tags ("staging-<sha>-<ts>", "staging-latest",
# "v1.2.3", "production-latest"). The repository names carry no environment,
# so with one state per environment only ONE stack may create them; the
# others read them. Set create_ecr_repositories = true in the stack that owns
# them (staging, by default) and false in every other stack in the same
# account. A stack in its own AWS account sets it to true.
resource "aws_ecr_repository" "api" {
  count = var.create_ecr_repositories ? 1 : 0

  name                 = "${var.project_name}-api"
  image_tag_mutability = "MUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }
}

resource "aws_ecr_repository" "frontend" {
  count = var.create_ecr_repositories ? 1 : 0

  name                 = "${var.project_name}-frontend"
  image_tag_mutability = "MUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }
}

data "aws_ecr_repository" "api" {
  count = var.create_ecr_repositories ? 0 : 1
  name  = "${var.project_name}-api"
}

data "aws_ecr_repository" "frontend" {
  count = var.create_ecr_repositories ? 0 : 1
  name  = "${var.project_name}-frontend"
}

locals {
  ecr_api_repository_url      = var.create_ecr_repositories ? aws_ecr_repository.api[0].repository_url : data.aws_ecr_repository.api[0].repository_url
  ecr_frontend_repository_url = var.create_ecr_repositories ? aws_ecr_repository.frontend[0].repository_url : data.aws_ecr_repository.frontend[0].repository_url

  # Lifecycle rules per tag family. The old single "keep the last 20 images"
  # rule counted staging pushes (one per merge to main) against production
  # releases, so a busy week expired the image of the previous release, and
  # the ECS circuit breaker could no longer roll production back to it.
  ecr_lifecycle_policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Expire untagged images after 7 days"
        selection = {
          tagStatus   = "untagged"
          countType   = "sinceImagePushed"
          countUnit   = "days"
          countNumber = 7
        }
        action = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "Keep the last 30 staging images"
        selection = {
          tagStatus     = "tagged"
          tagPrefixList = ["staging-"]
          countType     = "imageCountMoreThan"
          countNumber   = 30
        }
        action = { type = "expire" }
      },
      {
        rulePriority = 3
        description  = "Keep the last 50 production releases (v* tags)"
        selection = {
          tagStatus     = "tagged"
          tagPrefixList = ["v"]
          countType     = "imageCountMoreThan"
          countNumber   = 50
        }
        action = { type = "expire" }
      },
    ]
  })
}

resource "aws_ecr_lifecycle_policy" "api" {
  count = var.create_ecr_repositories ? 1 : 0

  repository = aws_ecr_repository.api[0].name
  policy     = local.ecr_lifecycle_policy
}

resource "aws_ecr_lifecycle_policy" "frontend" {
  count = var.create_ecr_repositories ? 1 : 0

  repository = aws_ecr_repository.frontend[0].name
  policy     = local.ecr_lifecycle_policy
}

# -----------------------------------------------------------------------------
# CloudWatch Log Groups
# -----------------------------------------------------------------------------
resource "aws_cloudwatch_log_group" "api" {
  name              = "/ecs/${var.project_name}-api-${var.environment}"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "frontend" {
  name              = "/ecs/${var.project_name}-frontend-${var.environment}"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "worker" {
  name              = "/ecs/${var.project_name}-worker-${var.environment}"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "beat" {
  name              = "/ecs/${var.project_name}-beat-${var.environment}"
  retention_in_days = var.log_retention_days
}
