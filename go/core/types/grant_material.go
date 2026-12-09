package types

import (
	"fmt"
	"io"
)

// nilText is what the Format methods write for a nil receiver, as fmt does.
const nilText = "<nil>"

// AWSAuthMethod selects how an aws_assume_role grant signs requests.
type AWSAuthMethod string

const (
	// AWSAuthIAMRole assumes AWSGrant.RoleARN through STS with AWSGrant.ExternalID.
	AWSAuthIAMRole AWSAuthMethod = "iam_role"

	// AWSAuthAccessKey signs with the static AWSGrant.AccessKeyID and SecretAccessKey.
	AWSAuthAccessKey AWSAuthMethod = "access_key"
)

// AWSGrant is the inline material of an aws_assume_role grant: an IAM role to assume,
// or a static access key. Its secret is already-decrypted plaintext held as a Secret.
type AWSGrant struct {
	// AuthMethod selects the credential strategy: AWSAuthIAMRole or AWSAuthAccessKey.
	AuthMethod AWSAuthMethod `json:"auth_method"`

	// RoleARN is the role assumed for AWSAuthIAMRole.
	RoleARN string `json:"role_arn,omitempty"`

	// ExternalID is the STS ExternalId sent on every AssumeRole for AWSAuthIAMRole
	// (required there). The role's trust policy requires it, which ties the role to the
	// tenant that owns it: without it, a tenant who registers another tenant's role ARN
	// could have the platform assume it for them (the confused-deputy problem). The
	// consumer's platform generates it per tenant and stores it with the connector; it is
	// never taken from tenant input, or a tenant could present another tenant's role ARN
	// together with that tenant's id. Format (STS's rule): 2–1224 characters of
	// [\w+=,.@:/-]; the S3 builder rejects anything else with CodeInvalidInput.
	ExternalID string `json:"external_id,omitempty"`

	// AccessKeyID is the access key id for AWSAuthAccessKey.
	AccessKeyID string `json:"access_key_id,omitempty"`

	// SecretAccessKey is the secret for AWSAuthAccessKey.
	SecretAccessKey Secret `json:"secret_access_key"`
}

// Format writes the grant with its secret masked, whatever the verb. It exists because
// fmt prints a struct reached through a pointer field under %s by its bad-verb path,
// which skips the Secret's own Format and would print the plaintext.
func (g *AWSGrant) Format(state fmt.State, _ rune) {
	if g == nil {
		_, _ = io.WriteString(state, nilText)

		return
	}

	_, _ = fmt.Fprintf(
		state,
		"{auth_method:%s role_arn:%s external_id:%s access_key_id:%s secret_access_key:%v}",
		g.AuthMethod,
		g.RoleARN,
		g.ExternalID,
		g.AccessKeyID,
		g.SecretAccessKey,
	)
}

// AppGrant is the inline material of an app_installation grant: a GitHub App's id, the
// installation the access token is minted for, and the App's private key.
type AppGrant struct {
	// PrivateKey is the App's PEM-encoded RSA private key.
	PrivateKey Secret `json:"private_key"`

	// AppID is the App's numeric id, the JWT issuer.
	AppID int64 `json:"app_id"`

	// InstallationID is the installation the access token is minted for.
	InstallationID int64 `json:"installation_id"`
}

// Format writes the grant with its private key masked, whatever the verb (see
// AWSGrant.Format for why).
func (g *AppGrant) Format(state fmt.State, _ rune) {
	if g == nil {
		_, _ = io.WriteString(state, nilText)

		return
	}

	_, _ = fmt.Fprintf(state, "{app_id:%d installation_id:%d private_key:%v}",
		g.AppID, g.InstallationID, g.PrivateKey)
}
