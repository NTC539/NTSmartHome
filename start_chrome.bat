@echo off
start "" "C:\Program Files\Google\Chrome\Application\chrome.exe" ^
  --user-data-dir="%~dp0chrome-profile" ^
  --remote-debugging-port=9222 ^
  --autoplay-policy=no-user-gesture-required ^
  "https://vk.com/music"