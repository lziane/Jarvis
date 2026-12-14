"""
GPU_IA Inference Engine
Manages llama.cpp server with Vulkan acceleration on Windows.
"""
import asyncio
import json
import logging
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
import aiohttp
import psutil

from .config import config


logger = logging.getLogger(__name__)


class InferenceEngine:
    """
    Manages local llama.cpp server with Vulkan backend.
    Ensures 100% local inference - no external API calls.
    """

    def __init__(self):
        self._process: Optional[subprocess.Popen] = None
        self._session: Optional[aiohttp.ClientSession] = None
        self._server_url: str = ""
        self._model_loaded: bool = False
        self._start_time: float = 0
        self._vram_usage_mb: int = 0

    @property
    def server_url(self) -> str:
        return self._server_url

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    @property
    def model_loaded(self) -> bool:
        return self._model_loaded

    def _build_server_command(self) -> List[str]:
        """Build llama.cpp server command with Vulkan acceleration."""
        inference_cfg = config.inference
        server_cfg = inference_cfg.get('server', {})
        model_cfg = inference_cfg.get('model', {})
        context_cfg = inference_cfg.get('context', {})

        model_path = Path(config.paths['models']) / model_cfg.get('file', 'Qwen3.5-4B-Q4_K_M.gguf')

        cmd = [
            "llama-server",
            "-m", str(model_path),
            "--host", server_cfg.get('host', '127.0.0.1'),
            "--port", str(server_cfg.get('port', 8080)),
            "--ctx-size", str(context_cfg.get('size', 8192)),
            "--n-gpu-layers", str(context_cfg.get('gpu_layers', -1)),  # -1 = all layers
            "--device", "Vulkan0",  # Use Vulkan0 device (AMD RX 6600 XT)
            "--no-webui",  # Disable web UI for security
            "--embedding",  # Enable embeddings for semantic search
            "--parallel", "1",  # Single model at a time
            "--cont-batching",  # Continuous batching for throughput
            "--flash-attn", "on",  # Flash attention for speed
            "--reasoning", "off",  # Disable Qwen3 thinking mode
        ]

        # Security: bind only to localhost
        if config.security.get('enforce_localhost_only', True):
            cmd.extend(["--host", "127.0.0.1"])

        return cmd

    async def start(self) -> bool:
        """Start llama.cpp server with Vulkan backend."""
        if self.is_running:
            logger.warning("Inference server already running")
            return True

        # Verify model exists
        model_path = Path(config.paths['models']) / config.inference.get('model', {}).get('file', '')
        if not model_path.exists():
            logger.error(f"Model not found: {model_path}")
            logger.error("Download from: https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF/resolve/main/Qwen3.5-4B-Q4_K_M.gguf")
            return False

        # Verify llama.cpp is available
        if not self._check_llama_cpp():
            logger.error("llama.cpp not found. Install with: scoop install llama.cpp")
            return False

        cmd = self._build_server_command()
        logger.info(f"Starting inference server: {' '.join(cmd[:5])}...")

        try:
            # Start server process
            self._process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if hasattr(subprocess, 'CREATE_NEW_PROCESS_GROUP') else 0
            )

            self._server_url = f"http://{config.inference['server']['host']}:{config.inference['server']['port']}"
            self._start_time = time.time()

            # Wait for server to be ready
            if await self._wait_for_ready():
                self._model_loaded = True
                await self._verify_gpu_loading()
                logger.info("Inference server started successfully with Vulkan acceleration")
                return True
            else:
                await self.stop()
                return False

        except Exception as e:
            logger.error(f"Failed to start inference server: {e}")
            await self.stop()
            return False

    def _check_llama_cpp(self) -> bool:
        """Check if llama.cpp server binary is available."""
        try:
            result = subprocess.run(["llama-server", "--version"],
                                  capture_output=True, text=True, timeout=5)
            return result.returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return False

    async def _wait_for_ready(self, timeout: float = 60.0) -> bool:
        """Wait for server to be ready to accept requests."""
        start = time.time()
        self._session = aiohttp.ClientSession()

        while time.time() - start < timeout:
            if self._process.poll() is not None:
                # Process died
                stdout, stderr = self._process.communicate()
                logger.error(f"Server process died. stdout: {stdout.decode()[:500]}")
                logger.error(f"stderr: {stderr.decode()[:500]}")
                return False

            try:
                async with self._session.get(f"{self._server_url}/health", timeout=aiohttp.ClientTimeout(total=2)) as resp:
                    if resp.status == 200:
                        return True
            except Exception:
                pass

            await asyncio.sleep(1.0)

        logger.error("Server did not become ready in time")
        return False

    async def _verify_gpu_loading(self) -> None:
        """Verify model layers are loaded on GPU via Vulkan."""
        try:
            # Check server props for GPU info
            async with self._session.get(f"{self._server_url}/props") as resp:
                if resp.status == 200:
                    props = await resp.json()
                    # Check for Vulkan/GPU info in props
                    logger.info(f"Server props: {json.dumps(props, indent=2)[:1000]}")

                    # Log VRAM usage if available
                    if 'vram_used' in props:
                        self._vram_usage_mb = props['vram_used']
                        logger.info(f"VRAM usage: {self._vram_usage_mb} MB")
        except Exception as e:
            logger.warning(f"Could not verify GPU loading: {e}")

    async def stop(self) -> None:
        """Stop inference server."""
        if self._process:
            logger.info("Stopping inference server...")
            self._process.terminate()
            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
            self._process = None

        if self._session:
            await self._session.close()
            self._session = None

        self._model_loaded = False
        logger.info("Inference server stopped")

    async def complete(self,
                       messages: List[Dict[str, str]],
                       temperature: float = 0.7,
                       max_tokens: int = 2048,
                       stream: bool = False,
                       **kwargs) -> Dict[str, Any]:
        """
        Generate completion using local model.
        Accepts messages in OpenAI chat format: [{"role": "...", "content": "..."}, ...]
        Returns dict with 'text', 'tokens', 'timing' keys.
        """
        if not self.is_running or not self._model_loaded:
            raise RuntimeError("Inference server not running")

        payload = {
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
            **kwargs
        }

        start_time = time.time()
        first_token_time = None

        try:
            if stream:
                return await self._stream_complete(payload, start_time)
            else:
                async with self._session.post(
                    f"{self._server_url}/v1/chat/completions",
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=300)
                ) as resp:
                    if resp.status != 200:
                        error = await resp.text()
                        raise RuntimeError(f"Inference error: {error}")

                    result = await resp.json()
                    elapsed = time.time() - start_time

                    # Handle Qwen3 thinking mode - response may be in reasoning_content
                    message = result['choices'][0]['message']
                    content = message.get('content', '')
                    reasoning_content = message.get('reasoning_content', '')

                    # If content is empty but reasoning_content has text, use reasoning_content
                    if not content and reasoning_content:
                        content = reasoning_content
                        logger.debug("Using reasoning_content as response (Qwen3 thinking mode)")

                    return {
                        "text": content,
                        "tokens": result.get('usage', {}),
                        "timing": {
                            "total_ms": elapsed * 1000,
                            "tokens_per_second": result.get('usage', {}).get('completion_tokens', 0) / elapsed if elapsed > 0 else 0
                        }
                    }
        except asyncio.TimeoutError:
            raise RuntimeError("Inference timeout")
        except Exception as e:
            logger.error(f"Inference error: {e}")
            raise

    async def _stream_complete(self, payload: Dict, start_time: float) -> Dict[str, Any]:
        """Stream completion tokens."""
        full_text = ""
        token_count = 0
        first_token_time = None

        async with self._session.post(
            f"{self._server_url}/v1/chat/completions",
            json=payload,
            timeout=aiohttp.ClientTimeout(total=300)
        ) as resp:
            async for line in resp.content:
                line = line.decode('utf-8').strip()
                if line.startswith('data: '):
                    data = line[6:]
                    if data == '[DONE]':
                        break
                    try:
                        chunk = json.loads(data)
                        # Handle both content and reasoning_content (Qwen3 thinking mode)
                        delta = chunk['choices'][0]['delta']
                        token_text = delta.get('content', '') or delta.get('reasoning_content', '')
                        if token_text:
                            if first_token_time is None:
                                first_token_time = time.time() - start_time
                            full_text += token_text
                            token_count += 1
                    except json.JSONDecodeError:
                        pass

        elapsed = time.time() - start_time
        return {
            "text": full_text,
            "tokens": {"completion_tokens": token_count},
            "timing": {
                "total_ms": elapsed * 1000,
                "first_token_ms": first_token_time * 1000 if first_token_time else 0,
                "tokens_per_second": token_count / elapsed if elapsed > 0 else 0
            }
        }

    async def embed(self, text: str) -> List[float]:
        """Generate embeddings for semantic search."""
        if not self.is_running:
            raise RuntimeError("Inference server not running")

        async with self._session.post(
            f"{self._server_url}/v1/embeddings",
            json={"input": text, "model": "qwen3.5-4b"},
            timeout=aiohttp.ClientTimeout(total=30)
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Embedding error: {await resp.text()}")
            result = await resp.json()
            return result['data'][0]['embedding']

    def get_stats(self) -> Dict[str, Any]:
        """Get engine statistics."""
        return {
            "running": self.is_running,
            "model_loaded": self._model_loaded,
            "server_url": self._server_url,
            "uptime_seconds": time.time() - self._start_time if self._start_time else 0,
            "vram_usage_mb": self._vram_usage_mb,
            "pid": self._process.pid if self._process else None
        }

    async def health_check(self) -> Dict[str, Any]:
        """Comprehensive health check for the inference engine."""
        health = {
            "status": "healthy",
            "checks": {},
            "timestamp": time.time()
        }

        # Check 1: Process running
        process_ok = self.is_running
        health["checks"]["process"] = {"status": "ok" if process_ok else "fail", "running": process_ok}
        if not process_ok:
            health["status"] = "unhealthy"

        # Check 2: Server responding
        server_ok = False
        if self._session and self.is_running:
            try:
                async with self._session.get(f"{self._server_url}/health", timeout=aiohttp.ClientTimeout(total=5)) as resp:
                    server_ok = resp.status == 200
                    health["checks"]["server"] = {"status": "ok" if server_ok else "fail", "http_status": resp.status}
            except Exception as e:
                health["checks"]["server"] = {"status": "fail", "error": str(e)}

        if not server_ok:
            health["status"] = "unhealthy"

        # Check 3: Model loaded
        model_ok = self._model_loaded
        health["checks"]["model"] = {"status": "ok" if model_ok else "fail", "loaded": model_ok}
        if not model_ok:
            health["status"] = "degraded"

        # Check 4: GPU/Vulkan (if available)
        try:
            if self._session and self.is_running:
                async with self._session.get(f"{self._server_url}/props", timeout=aiohttp.ClientTimeout(total=5)) as resp:
                    if resp.status == 200:
                        props = await resp.json()
                        gpu_ok = props.get('gpu', False) or 'vulkan' in str(props).lower()
                        health["checks"]["gpu"] = {"status": "ok" if gpu_ok else "warn", "props": props}
                    else:
                        health["checks"]["gpu"] = {"status": "warn", "note": "props endpoint unavailable"}
        except Exception as e:
            health["checks"]["gpu"] = {"status": "warn", "error": str(e)}

        # Check 5: VRAM
        if self._vram_usage_mb > 0:
            health["checks"]["vram"] = {"status": "ok", "usage_mb": self._vram_usage_mb}
        else:
            health["checks"]["vram"] = {"status": "unknown", "usage_mb": 0}

        return health

    async def readiness_check(self) -> Dict[str, Any]:
        """Kubernetes-style readiness check."""
        return {
            "ready": self.is_running and self._model_loaded,
            "server_url": self._server_url,
            "model_loaded": self._model_loaded
        }

    async def liveness_check(self) -> Dict[str, Any]:
        """Kubernetes-style liveness check."""
        return {
            "alive": self.is_running,
            "pid": self._process.pid if self._process else None,
            "uptime_seconds": time.time() - self._start_time if self._start_time else 0
        }


# Global inference engine instance
inference_engine = InferenceEngine()