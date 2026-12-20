<?php

namespace Kanboard\Plugin\McpAuth;

use Kanboard\Core\Base;
use Kanboard\Model\UserModel;

/**
 * Who does this Google access token belong to, and which Kanboard user is that?
 *
 * Kanboard asks Google directly (tokeninfo), so nothing the MCP server says
 * about identity is trusted on its own: a call runs as a user only while the
 * MCP holds a live Google token that user granted to Kanboard's Google client.
 *
 * Accepted only if the token was issued to one of the allowed Google OAuth
 * client IDs (by default Kanboard's own Google sign-in client), its email is
 * verified, and (if domains are configured) the email is in one of them.
 */
class GoogleToken extends Base
{
    const PASSWORD_PREFIX = 'mcp-google.';
    const CACHE_TTL = 300;

    /**
     * What an OAuth access token can contain (RFC 6750 b64token), with a
     * length cap. Anything else is refused before it reaches the
     * Authorization header of the request to Google: a CR or LF in it would
     * add headers to that request.
     */
    const TOKEN_PATTERN = '/^[A-Za-z0-9\-._~+\/]+=*$/D';
    const TOKEN_MAX_LENGTH = 4096;

    /**
     * MCP_AUTH_EMAIL_FALLBACK is on (see usernames()).
     */
    public static function emailFallback()
    {
        return defined('MCP_AUTH_EMAIL_FALLBACK') && MCP_AUTH_EMAIL_FALLBACK;
    }

    /**
     * True if $accessToken has the shape of an OAuth access token.
     */
    public static function wellFormed($accessToken)
    {
        return is_string($accessToken)
            && strlen($accessToken) <= self::TOKEN_MAX_LENGTH
            && preg_match(self::TOKEN_PATTERN, $accessToken) === 1;
    }

    /**
     * The Kanboard username for $accessToken, or null.
     */
    public function username($accessToken)
    {
        $result = $this->lookup($accessToken);

        return $result['username'] ?? null;
    }

    /**
     * ['username' => ...], or ['error' => 'invalid_token' | 'no_user' |
     * 'ambiguous' | '2fa'].
     *
     * 2FA users are refused here: Kanboard's API accepts only personal API
     * tokens for them, and every refused call would count towards locking
     * their account.
     */
    public function lookup($accessToken)
    {
        $identity = $this->identity($accessToken);
        if ($identity === null) {
            return ['error' => 'invalid_token'];
        }

        $matches = $this->usernames($identity['sub'], $identity['email']);
        if (count($matches) !== 1) {
            return ['error' => empty($matches) ? 'no_user' : 'ambiguous'];
        }

        if ($this->userModel->has2FA($matches[0])) {
            return ['error' => '2fa'];
        }

        return ['username' => $matches[0]];
    }

    /**
     * Allowed audiences: MCP_AUTH_GOOGLE_CLIENT_IDS (comma-separated, in
     * config.php), else Kanboard's own Google sign-in client ID.
     */
    public function clientIds()
    {
        if (defined('MCP_AUTH_GOOGLE_CLIENT_IDS') && MCP_AUTH_GOOGLE_CLIENT_IDS) {
            $ids = MCP_AUTH_GOOGLE_CLIENT_IDS;
        } elseif (defined('GOOGLE_CLIENT_ID') && GOOGLE_CLIENT_ID) {
            $ids = GOOGLE_CLIENT_ID;
        } else {
            $ids = (string) $this->configModel->get('google_client_id');
        }

        return array_values(array_filter(array_map('trim', explode(',', $ids))));
    }

    /**
     * Allowed email domains: MCP_AUTH_EMAIL_DOMAINS, else the Google
     * plugin's "google_email_domains" setting; empty means any.
     */
    public function emailDomains()
    {
        $domains = defined('MCP_AUTH_EMAIL_DOMAINS') ? MCP_AUTH_EMAIL_DOMAINS : (string) $this->configModel->get('google_email_domains');

        return array_values(array_filter(array_map(function ($d) {
            return strtolower(ltrim(trim($d), '@'));
        }, preg_split('/[\s,]+/', $domains))));
    }

    /**
     * ['sub' => ..., 'email' => ...] for a valid token, else null.
     */
    public function identity($accessToken)
    {
        $clientIds = $this->clientIds();
        if (! self::wellFormed($accessToken) || empty($clientIds)) {
            return null;
        }

        $info = $this->tokenInfo($accessToken);

        $audience = $info['aud'] ?? ($info['azp'] ?? '');
        if (! in_array($audience, $clientIds, true)) {
            return null;
        }

        $sub = (string) ($info['sub'] ?? '');
        $email = (string) ($info['email'] ?? '');
        $verified = in_array($info['email_verified'] ?? '', [true, 'true'], true);
        if ($sub === '' || $email === '' || ! $verified || (int) ($info['expires_in'] ?? 0) <= 0) {
            return null;
        }

        $domains = $this->emailDomains();
        $domain = strtolower(substr(strrchr($email, '@') ?: '', 1));
        if (! empty($domains) && ! in_array($domain, $domains, true)) {
            return null;
        }

        return ['sub' => $sub, 'email' => $email];
    }

    /**
     * Google's tokeninfo for the token, cached on disk for up to CACHE_TTL
     * seconds (never past the token's expiry) under a hash of the token; the
     * token itself is never stored.
     */
    private function tokenInfo($accessToken)
    {
        $file = $this->cacheFile($accessToken);
        if ($file !== null && is_readable($file)) {
            $cached = json_decode((string) @file_get_contents($file), true);
            if (is_array($cached) && ($cached['_until'] ?? 0) > time()) {
                $cached['expires_in'] = $cached['_until'] - time();
                return $cached;
            }
        }

        $url = defined('MCP_AUTH_TOKENINFO_URL') ? MCP_AUTH_TOKENINFO_URL : 'https://oauth2.googleapis.com/tokeninfo';
        $info = $this->httpClient->getJson($url, ['Authorization: Bearer '.$accessToken]);
        if (! is_array($info) || isset($info['error']) || isset($info['error_description'])) {
            return [];
        }

        $ttl = min(self::CACHE_TTL, (int) ($info['expires_in'] ?? 0));
        if ($file !== null && $ttl > 0) {
            if (mt_rand(1, 50) === 1) {
                $this->pruneCache(dirname($file));
            }

            $keep = array_intersect_key($info, array_flip(['aud', 'azp', 'sub', 'email', 'email_verified']));
            $keep['_until'] = time() + $ttl;
            @file_put_contents($file, json_encode($keep), LOCK_EX);
        }

        return $info;
    }

    private function pruneCache($dir)
    {
        foreach (glob($dir.DIRECTORY_SEPARATOR.'*.json') ?: [] as $old) {
            if (@filemtime($old) < time() - self::CACHE_TTL) {
                @unlink($old);
            }
        }
    }

    private function cacheFile($accessToken)
    {
        $dir = CACHE_DIR.DIRECTORY_SEPARATOR.'mcp-auth';
        if (! is_dir($dir) && ! @mkdir($dir, 0700, true)) {
            return null;
        }

        return $dir.DIRECTORY_SEPARATOR.hash('sha256', $accessToken).'.json';
    }

    /**
     * Active users for this Google account, by google_id: set by Kanboard's
     * own Google sign-in, which is also how Kanboard itself matches Google
     * accounts. So a person links their account by signing in to Kanboard
     * with Google once.
     *
     * Matching by email is off by default: Kanboard lets users edit their own
     * email and doesn't keep emails unique, so anyone could point a colleague's
     * Google account at their own Kanboard user, or block it. Turn it on with
     * define('MCP_AUTH_EMAIL_FALLBACK', true) only where users can't change
     * their email. It then matches only if exactly one active user has the
     * email and that user has no google_id (a linked user with the same email
     * blocks the match).
     */
    private function usernames($sub, $email)
    {
        $rows = $this->db->table(UserModel::TABLE)
            ->columns('username')
            ->eq('google_id', $sub)
            ->eq('is_active', 1)
            ->findAll();

        if (! empty($rows) || ! self::emailFallback()) {
            return array_column($rows, 'username');
        }

        // ILIKE narrows the search; '_' and '%' in an address are wildcards
        // there, so the exact case-insensitive comparison decides.
        $rows = $this->db->table(UserModel::TABLE)
            ->columns('username', 'email', 'google_id')
            ->ilike('email', $email)
            ->eq('is_active', 1)
            ->findAll();

        $exact = array_filter($rows, function ($row) use ($email) {
            return strcasecmp((string) $row['email'], $email) === 0;
        });

        if (count($exact) !== 1) {
            return array_column($exact, 'username');
        }

        // A user already linked to another Google account is not up for grabs.
        $only = reset($exact);

        return empty($only['google_id']) ? [$only['username']] : [];
    }
}
