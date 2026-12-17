@echo off
rem Installed by /tempa:install-cli on Windows: runs the tempa CLI of the newest Tempa plugin Claude Code started, from
rem PowerShell and cmd (they only run files with an extension in PATHEXT; scripts/tempa is for Git Bash, macOS, Linux).
rem The plugin's launcher records its path in ~/.tempa/launcher-path whenever it runs its bundled CLI; Claude Code
rem runs it through Git Bash, so the path is in its form (/c/Users/...). Its Windows twin is tempa-launch.cmd, next
rem to it. No labels: this file is checked out with LF (.gitattributes).
setlocal
set "home=%TEMPA_HOME%"
if not defined home set "home=%USERPROFILE%\.tempa"
set "launcher="
if exist "%home%\launcher-path" set /p launcher=<"%home%\launcher-path"
if not defined launcher (
  echo tempa: the Tempa plugin's CLI was not found; start Claude Code once, or run /tempa:install-cli again 1>&2
  exit /b 127
)
rem /c/Users/... becomes C:/Users/..., then every / a backslash.
if "%launcher:~0,1%"=="/" if "%launcher:~2,1%"=="/" set "launcher=%launcher:~1,1%:%launcher:~2%"
set "launcher=%launcher:/=\%.cmd"
if not exist "%launcher%" (
  echo tempa: %launcher% is missing; start Claude Code once, or run /tempa:install-cli again 1>&2
  exit /b 127
)
endlocal & call "%launcher%" %*
