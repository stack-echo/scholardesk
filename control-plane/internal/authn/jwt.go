// Package authn 实现 JWT（HS256）签发与校验。
// 角色只有两级：admin（本人）/ agent（智能体面服务身份）——技术设计 §10。
package authn

import (
	"errors"
	"fmt"
	"time"

	"github.com/golang-jwt/jwt/v5"
)

// 角色常量。治理面与执行面的权限隔离靠这两级落地。
const (
	RoleAdmin = "admin"
	RoleAgent = "agent"
)

// Claims 是本项目冻结的 JWT 载荷。
type Claims struct {
	Role string `json:"role"`
	jwt.RegisteredClaims
}

// IssueToken 签发 HS256 token。sub 为主体标识（如 "me" / "agent-plane"）。
func IssueToken(secret, role, sub string, ttl time.Duration) (string, error) {
	if role != RoleAdmin && role != RoleAgent {
		return "", fmt.Errorf("unknown role %q", role)
	}
	now := time.Now()
	claims := Claims{
		Role: role,
		RegisteredClaims: jwt.RegisteredClaims{
			Subject:   sub,
			IssuedAt:  jwt.NewNumericDate(now),
			ExpiresAt: jwt.NewNumericDate(now.Add(ttl)),
		},
	}
	return jwt.NewWithClaims(jwt.SigningMethodHS256, claims).SignedString([]byte(secret))
}

// VerifyToken 校验签名与有效期，返回载荷；任何失败统一为 ErrInvalidToken。
var ErrInvalidToken = errors.New("invalid token")

func VerifyToken(secret, tokenString string) (*Claims, error) {
	var claims Claims
	_, err := jwt.ParseWithClaims(tokenString, &claims, func(t *jwt.Token) (any, error) {
		if _, ok := t.Method.(*jwt.SigningMethodHMAC); !ok {
			return nil, fmt.Errorf("unexpected signing method %v", t.Header["alg"])
		}
		return []byte(secret), nil
	})
	if err != nil {
		return nil, fmt.Errorf("%w: %v", ErrInvalidToken, err)
	}
	return &claims, nil
}
