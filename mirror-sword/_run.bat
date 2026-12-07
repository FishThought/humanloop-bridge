@echo off
cd /d D:\Project\humanloop-bridge
set chrome="C:\Program Files\Google\Chrome\Application\chrome.exe"
set tmp=%TEMP%\sw5
md "%tmp%" 2>nul
"%chrome%" --headless=new --disable-gpu --no-first-run --user-data-dir="%tmp%" --window-size=1600,1000 --virtual-time-budget=6000 --enable-logging=stderr --dump-dom "file:///D:\Project\humanloop-bridge/mirror-sword/index.html" > "%tmp%\dom.html" 2> "%tmp%\err.txt"
echo "--- JS ERRORS ---"
findstr /i "CONSOLE\|Uncaught\|Error\|SyntaxError" "%tmp%\err.txt" || echo "(clean)"
echo "--- NODE DIVS in DOM ---"
findstr /c:"class=" "%tmp%\dom.html" | findstr /c:"node" | head -20
echo "--- SVG PATHS ---"
findstr /c:"<path" "%tmp%\dom.html" | head -20
