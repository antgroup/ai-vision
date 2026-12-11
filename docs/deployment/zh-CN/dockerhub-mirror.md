# 将发布镜像同步到 Docker Hub

[English](../en/dockerhub-mirror.md)

手动触发 [Mirror release to Docker Hub](../../../.github/workflows/dockerhub-mirror.yml)
可同步一个已发布的精确版本。首次和默认版本为 **v0.7.1**。流程不遍历历史版本，
不移动 `latest` 或 Daily 别名，不重新构建产品镜像，也不修改已有 Release 附件。

## 配置和触发

1. 创建 Docker Hub 账号或组织，以及六个**公开**仓库：`all-in-one`、`frontend`、
   `backend`、`ingest-gateway`、`diagnosis`、`data-backend`。默认命名空间为
   `antaivision`。
2. 在 `antgroup/ai-vision` 的 Actions Secrets 中配置 `DOCKERHUB_USERNAME` 和
   `DOCKERHUB_TOKEN`。Token 需要这六个仓库的读写权限，不能使用账号密码；
   凭证不进入工作流输入、文件或日志。
3. 将工作流合入默认分支后，在 **Actions → Mirror release to Docker Hub → Run workflow**
   选择已审查的 ref、`release_tag=v0.7.1` 和实际命名空间。
4. 最后的 `result` 必须通过。复制完成但冒烟失败、取消或跳过均不算验收通过。
   冒烟失败时版本标签可能已经存在；可重跑同版本以修复缺失 blob 并重做冒烟。
   已有同版本标签指向不同内容时，流程拒绝覆盖。

GHCR 源镜像仍由产品仓库维护。工作流仅在 All-in-One 的 GHCR 镜像不存在时，
需要 package write 权限导入已发布附件中的镜像。若对用户提供 GHCR 选择，
还需将新增 `all-in-one` GHCR package 配置为公开。账号、仓库、Secrets 和首次发布
是独立前提，本地源码检查不会创建这些资源。

## 复制与验收

脚本下载并校验 Release 清单、两个架构的 All-in-One 清单、Linux CLI 和辅助脚本。
五个服务使用该 Release 固定的 GHCR index，包括 data-backend；OceanBase CE 和
seekdb 继续使用单独固定的上游 Docker Hub digest。

较早的 All-in-One Release 只有 Docker 压缩包。流程校验原始附件后导入 GHCR，
比对两个架构的 config 身份，再组合多架构 index。已有版本也必须符合 Release 身份。
复制使用经 SHA-256 校验的 `regctl`，递归保留平台清单和 OCI referrers，要求源与目标
index 字节一致，并通过匿名访问回读 Docker Hub 的 index、子清单和 config。
`dockerhub-release` artifact 保留原始发布资料和记录精确源/目标 digest 的 `mirror.json`。
复制记录明确标记冒烟未运行；运行验收以独立冒烟记录和最终任务为准。

复制成功后，在独立 runner 上运行冒烟。GitHub 托管任务不登录 registry。
自定义分布式 runner 可能已有凭证或镜像缓存，复制任务仍独立验证匿名访问。

- 分布式 Linux amd64：已发布 CLI、五个 Docker Hub 服务镜像、分别固定的 OceanBase CE
  和 seekdb；验证健康、SQL/鉴权、OTLP 与原生 memory 回读、recast 持久化和清理。
- All-in-One 原生 Linux amd64/arm64：当前安装器拉取 Docker Hub digest，并与已发布
  config 比对；验证注册、示例遥测、memory、诊断、关闭、保留卷重建。
  记录同时标明发布源码和冒烟源码，不将 registry 验证表述为压缩包格式的重新验收。

## 用户选择镜像源

`ob-labs/ai-vision-skills` 部署 Skill 提供 Docker Hub（默认）、GHCR 和 All-in-One
离线包。新安装时 Skill 默认传入 `--image-source dockerhub`。独立产品安装器保留原有
Release 压缩包默认值，并支持 `--image-source dockerhub|ghcr|archive`。v0.7.1 的
registry 安装使用更新后的 Skill 内置安装器。

分布式安装通过 [image_source.py](../../../deploy/scripts/image_source.py) 从已验证的
原始 manifest 生成镜像变量，保留 digest，同时覆盖旧变量和产品角色别名。
将这些值合入私有部署配置，并同步修改优先级更高的镜像命令行参数。
保留原始 provenance manifest、数据库、凭证、状态和历史下界。
镜像缺失时明确报告，不能静默换源或换版本。

## 本地检查

```sh
python3 -m unittest discover -s scripts/ci -p 'test_dockerhub_mirror.py'
python3 -m unittest discover -s deploy/all-in-one
python3 scripts/ci/dockerhub_mirror.py prepare --release-tag v0.7.1 --directory /tmp/aiv-release-check
python3 deploy/scripts/image_source.py --manifest /tmp/aiv-release-check/release-manifest.json --source dockerhub --check
```

`prepare` 读取公开 Release 并写入新的本地目录；registry 写操作限于官方工作流。
单元测试使用 fixture，源码或发布资料校验通过不能证明 Docker Hub 发布或远端冒烟成功。
审查时保留实际运行链接和验收记录。
