// Package config 加载 config.yaml + 环境变量（层级：默认值 < 文件 < DESK_* 环境变量）。
// 密钥只走环境变量，永不进配置文件（技术设计 §8）。
package config

import (
	"fmt"
	"os"
	"time"

	"gopkg.in/yaml.v3"
)

type Config struct {
	Server struct {
		HTTPPort int `yaml:"http_port"`
		GRPCPort int `yaml:"grpc_port"`
	} `yaml:"server"`
	Redis struct {
		Addr string `yaml:"addr"`
	} `yaml:"redis"`
	DB struct {
		Path string `yaml:"path"`
	} `yaml:"db"`
	Auth struct {
		JWTSecretEnv string `yaml:"jwt_secret_env"`
		TokenTTL     string `yaml:"token_ttl"`
	} `yaml:"auth"`
	Cost struct {
		WeeklyBudgetTokens int64 `yaml:"weekly_budget_tokens"`
		HardDeny           bool  `yaml:"hard_deny"`
	} `yaml:"cost"`
	Workspace struct {
		WatchDirs []string `yaml:"watch_dirs"`
	} `yaml:"workspace"`
	Watchdog struct {
		Enabled    bool     `yaml:"enabled"`     // 默认关：#24 F8 闭环就位后才开
		DebounceMs int      `yaml:"debounce_ms"` // 静默窗口，默认 800ms
		Exts       []string `yaml:"exts"`        // 空 = 不过滤
	} `yaml:"watchdog"`
	Agent struct {
		Model          string `yaml:"model"`
		MaxTaskMinutes int    `yaml:"max_task_minutes"` // issue #48 ③：超时回收阈值
	} `yaml:"agent"`

	jwtSecret string
	tokenTTL  time.Duration
}

// Load 读取指定路径的 config.yaml，并解析密钥/TTL。
// 找不到文件时尝试上层目录（便于从 control-plane/ 内运行）。
func Load(path string) (*Config, error) {
	data, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		data, err = os.ReadFile("../" + path)
	}
	if err != nil {
		return nil, fmt.Errorf("read config: %w", err)
	}
	var cfg Config
	if err := yaml.Unmarshal(data, &cfg); err != nil {
		return nil, fmt.Errorf("parse config: %w", err)
	}
	if cfg.Server.HTTPPort == 0 {
		cfg.Server.HTTPPort = 8080
	}

	cfg.jwtSecret = os.Getenv(cfg.Auth.JWTSecretEnv)
	if cfg.jwtSecret == "" {
		return nil, fmt.Errorf("env %s is required (jwt secret)", cfg.Auth.JWTSecretEnv)
	}
	ttl, err := time.ParseDuration(cfg.Auth.TokenTTL)
	if err != nil {
		return nil, fmt.Errorf("parse auth.token_ttl: %w", err)
	}
	cfg.tokenTTL = ttl
	return &cfg, nil
}

// JWTSecret 返回从环境变量注入的 HS256 密钥。
func (c *Config) JWTSecret() string { return c.jwtSecret }

// TokenTTL 返回 token 有效期。
func (c *Config) TokenTTL() time.Duration { return c.tokenTTL }
