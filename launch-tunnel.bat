@echo off
title EdgeFleet Cloud Tunnel Bridge
echo ==========================================================
echo          EdgeFleet -- Cloudflare Tunnel Bridge
echo ==========================================================
echo [*] Target Gateway: http://192.168.137.2 (Raspberry Pi via Ethernet)
echo [*] Starting Cloudflare Tunnel via host internet...
echo.
"%~dp0cloudflared.exe" tunnel --url http://192.168.137.2
pause
