@echo off
setlocal
rem Called from a unique staging directory containing src at a verified revision.
set "TOOLS=%~dp0..\logs\dspine"
call "%TOOLS%\msvc\setup_x64.bat" || exit /b 1
set "PATH=%TOOLS%\env\Scripts;%PATH%"
set "GIT_CONFIG_COUNT=1"
set "GIT_CONFIG_KEY_0=safe.directory"
set "GIT_CONFIG_VALUE_0=%CD:\=/%/src"
cmake -S src -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=86 -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DGGML_NATIVE=ON || exit /b 1
cmake --build build --target llama-server -j 8 || exit /b 1
