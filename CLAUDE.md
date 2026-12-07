# CLAUDE.md

最高规则与防回归守则的单一事实源为根目录 [AGENTS.md](AGENTS.md)；系统全景见 [063 总交接](docs/ACTIVE/063_PROJECT_HANDOVER_AND_JHEMR_INTEGRATION_MAP_20261119.md)，文档导航见 [docs/INDEX.md](docs/INDEX.md)，多 AI 启动见 [开发起步包/README.md](开发起步包/README.md)。

## 常用命令

命令唯一来源 = `AGENTS.md` §4，此处不重复维护；仅保留两条常用运维辅助命令：

```bash
# RBAC 角色与权限首次初始化
python scripts/init_rbac.py

# 查看生产/本地容器实时日志
docker logs -f med-audit
```
