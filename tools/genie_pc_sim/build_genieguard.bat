@echo off
rem Builds GenieGuard.exe (needs the .NET 8 SDK) into C:\GenieSim\GenieGuard – the path the wrapper uses by default.
dotnet publish "%~dp0GenieGuardApp\GenieGuardApp.csproj" -c Release -r win-x64 --self-contained false -o C:\GenieSim\GenieGuard
