<?php

namespace Kanboard\Plugin\McpAuth;

use Kanboard\Core\Plugin\Base;
use Kanboard\Core\Security\Role;
use Kanboard\Plugin\McpAuth\Auth\McpGoogleAuth;

/**
 * Lets the kanboard-mcp server act as a user who signed in to it with Google.
 *
 * The MCP server forwards the user's own Google access token; Kanboard checks
 * it with Google (GoogleToken) and runs the call as the matching user. The
 * MCP server holds no secret that lets it act as anyone else.
 *
 *  - McpGoogleAuth: JSON-RPC password provider for "mcp-google.<token>".
 *  - McpResolveController: Google token -> the owner's Kanboard username.
 */
class Plugin extends Base
{
    public function initialize()
    {
        $this->authenticationManager->register(new McpGoogleAuth($this->container));
        $this->applicationAccessMap->add('McpResolveController', 'resolve', Role::APP_PUBLIC);
    }

    public function getPluginName()
    {
        return 'McpAuth';
    }

    public function getPluginDescription()
    {
        return t('Lets the kanboard-mcp server act as a user who signed in to it with Google.');
    }

    public function getPluginAuthor()
    {
        return 'Agileworks Group';
    }

    public function getPluginVersion()
    {
        return '1.0.1';
    }

    public function getPluginHomepage()
    {
        return 'https://github.com/johlan456/kanboard-mcp';
    }

    public function getCompatibleVersion()
    {
        return '>=1.2.58';
    }
}
