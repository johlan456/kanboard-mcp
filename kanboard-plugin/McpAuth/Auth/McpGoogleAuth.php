<?php

namespace Kanboard\Plugin\McpAuth\Auth;

use Kanboard\Core\Base;
use Kanboard\Core\Security\PasswordAuthenticationProviderInterface;
use Kanboard\Model\UserModel;
use Kanboard\Plugin\McpAuth\GoogleToken;
use Kanboard\User\DatabaseUserProvider;

/**
 * JSON-RPC password "mcp-google.<Google access token>": accepted for the
 * username only if Google confirms the token belongs to that user's Google
 * account (see GoogleToken). The web login form never accepts it.
 *
 * Users with 2FA are not covered: for them Kanboard's API middleware allows
 * personal API tokens only, and they keep using a token with the MCP server.
 */
class McpGoogleAuth extends Base implements PasswordAuthenticationProviderInterface
{
    protected $userInfo = [];
    protected $username = '';
    protected $password = '';

    public function getName()
    {
        return 'McpAuth';
    }

    public function authenticate()
    {
        if (session_get('scope') !== 'API' || strpos($this->password, GoogleToken::PASSWORD_PREFIX) !== 0) {
            return false;
        }

        // Check the user before asking Google: anyone can send this password
        // to the public JSON-RPC endpoint, and a failure for a username that
        // doesn't exist never locks, so without this every attempt would cost
        // a call to Google.
        $user = $this->db
            ->table(UserModel::TABLE)
            ->columns('id', 'google_id', 'twofactor_activated')
            ->eq('username', $this->username)
            ->eq('is_active', 1)
            ->findOne();

        if (empty($user) || ! empty($user['twofactor_activated'])) {
            return false;
        }

        // Without the email fallback only a linked user can ever match.
        if (empty($user['google_id']) && ! GoogleToken::emailFallback()) {
            return false;
        }

        $token = substr($this->password, strlen(GoogleToken::PASSWORD_PREFIX));
        $owner = (new GoogleToken($this->container))->username($token);
        if ($owner === null || $owner !== $this->username) {
            return false;
        }

        $this->userInfo = ['id' => $user['id']];

        return true;
    }

    public function getUser()
    {
        return empty($this->userInfo) ? null : new DatabaseUserProvider($this->userInfo);
    }

    public function setUsername($username)
    {
        $this->username = $username;
    }

    public function setPassword($password)
    {
        $this->password = (string) $password;
    }
}
