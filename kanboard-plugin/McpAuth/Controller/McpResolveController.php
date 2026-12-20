<?php

namespace Kanboard\Plugin\McpAuth\Controller;

use Kanboard\Controller\BaseController;
use Kanboard\Plugin\McpAuth\GoogleToken;

/**
 * POST ?controller=McpResolveController&action=resolve&plugin=McpAuth
 * Body: {"access_token": "<Google access token>"}
 *
 * Which Kanboard user owns this Google token? 200 {"username"}, 401 token not
 * valid for this Kanboard, 403 that user has 2FA, 404 no user, 409 more than
 * one user, 503 no Google client ID configured. Public route: the token is the proof, and it only
 * ever reveals the token owner's own username.
 */
class McpResolveController extends BaseController
{
    public function resolve()
    {
        if (! $this->request->isPost()) {
            $this->response->json(['error' => 'method_not_allowed'], 405);
            return;
        }

        $google = new GoogleToken($this->container);
        if (empty($google->clientIds())) {
            $this->response->json(['error' => 'not_configured'], 503);
            return;
        }

        $data = json_decode($this->request->getBody(), true);
        $result = $google->lookup(is_array($data) ? ($data['access_token'] ?? '') : '');

        $status = ['invalid_token' => 401, '2fa' => 403, 'no_user' => 404, 'ambiguous' => 409];
        $this->response->json($result, isset($result['error']) ? $status[$result['error']] : 200);
    }
}
