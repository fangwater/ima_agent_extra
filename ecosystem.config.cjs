const path = require("path");

const PROJECT_ROOT = "/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra";

module.exports = {
  apps: [
    {
      name: "ima-digest-v2-web",
      cwd: PROJECT_ROOT,
      script: path.join(PROJECT_ROOT, ".venv-agent/bin/python"),
      args: "-m agent.luna_digest_v2_web --host 0.0.0.0 --port 8790",
      interpreter: "none",
      exec_mode: "fork",
      instances: 1,
      autorestart: true,
      max_restarts: 10,
      restart_delay: 2000,
      env: {
        TMPDIR: path.join(PROJECT_ROOT, "tmp"),
        PIP_CACHE_DIR: path.join(PROJECT_ROOT, ".cache/pip"),
        PYTHONUNBUFFERED: "1",
        DIGEST_V2_WEB_PORT: "8790",
      },
      out_file: path.join(PROJECT_ROOT, "logs/pm2-digest-v2-web-out.log"),
      error_file: path.join(PROJECT_ROOT, "logs/pm2-digest-v2-web-err.log"),
      merge_logs: true,
      time: true,
    },
    {
      name: "factor-research-server",
      cwd: PROJECT_ROOT,
      script: "/mnt/nvme-raid0-28t/fanghaizhou/miniforge3/bin/python",
      args: "-m factor_harness.research_server --host 0.0.0.0 --port 18788",
      interpreter: "none",
      exec_mode: "fork",
      instances: 1,
      autorestart: true,
      max_restarts: 10,
      restart_delay: 2000,
      env: {
        TMPDIR: path.join(PROJECT_ROOT, "tmp"),
        PIP_CACHE_DIR: path.join(PROJECT_ROOT, ".cache/pip"),
        PGSERVICEFILE: path.join(PROJECT_ROOT, "postgresql/pg_service.conf"),
        PYTHONUNBUFFERED: "1",
        TZ: "Asia/Shanghai",
        FACTOR_RESEARCH_PORT: "18788",
      },
      out_file: path.join(PROJECT_ROOT, "logs/pm2-factor-research-server-out.log"),
      error_file: path.join(PROJECT_ROOT, "logs/pm2-factor-research-server-err.log"),
      merge_logs: true,
      time: true,
    },
  ],
};
