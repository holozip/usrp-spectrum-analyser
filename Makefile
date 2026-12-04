PREFIX ?= /usr/local
PYTHON ?= $(shell command -v python3)
CUDA_HOME ?= /usr/local/cuda
CUDA_ARCHITECTURES ?= native

.PHONY: firmware-build firmware-diagnose firmware-install firmware-install-retune
.PHONY: transcription-setup transcription-setup-atco2 transcription-setup-cuda
.PHONY: paging-setup
.PHONY: ramses-setup

PAGING_RELEASE := 1.6.1
PAGING_ARCHIVE := build/paging/multimon-ng-$(PAGING_RELEASE).tar.gz
PAGING_SHA256 := aa8193e70037a9c9a5f6b3ff3b23c84a8809cd55580fa73a21395ad512cbeb63

firmware-build:
	./scripts/build-firmware.sh build

firmware-diagnose:
	./scripts/build-firmware.sh diagnose

firmware-install:
	./scripts/build-firmware.sh install

firmware-install-retune:
	cd resources/firmware && sha256sum --check SHA256SUMS
	install -D -m 0644 -- resources/firmware/usrp_b210_retune.bin "$(DESTDIR)$(PREFIX)/share/uhd/images/usrp_b210_retune.bin"

paging-setup: $(PAGING_ARCHIVE)
	printf '%s  %s\n' "$(PAGING_SHA256)" "$(PAGING_ARCHIVE)" | sha256sum --check
	mkdir -p build/paging/src
	tar -xzf "$(PAGING_ARCHIVE)" --strip-components=1 -C build/paging/src
	cmake -S build/paging/src -B build/paging/compile -DCMAKE_BUILD_TYPE=Release \
		-DCMAKE_INSTALL_PREFIX="$(CURDIR)/build/paging" \
		-DX11_SUPPORT=OFF -DPULSE_AUDIO_SUPPORT=OFF
	cmake --build build/paging/compile --parallel
	cmake --install build/paging/compile

$(PAGING_ARCHIVE):
	mkdir -p "$(@D)"
	curl --fail --location --silent --show-error --output "$@.tmp" \
		https://api.github.com/repos/EliasOenal/multimon-ng/tarball/$(PAGING_RELEASE)
	printf '%s  %s\n' "$(PAGING_SHA256)" "$@.tmp" | sha256sum --check
	mv "$@.tmp" "$@"

# Install the full RAMSES-II payload registry in the receiver's local build directory.
ramses-setup:
	uv --cache-dir build/ramses/uv-cache pip install --python "$(PYTHON)" --target build/ramses/python --only-binary :all: ramses-rf==0.61.5

# Install the optional local English recognizer used by Band Monitor.
transcription-setup:
	uv --cache-dir build/transcription/uv-cache pip install --python "$(PYTHON)" --target build/transcription/python --only-binary :all: pywhispercpp==1.5.1
	env HF_HUB_DISABLE_IMPLICIT_TOKEN=1 HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_XET=1 HF_HUB_CACHE=build/transcription/hub-cache hf download ggerganov/whisper.cpp ggml-base.en-q8_0.bin --local-dir build/transcription
	env HF_HUB_DISABLE_IMPLICIT_TOKEN=1 HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_XET=1 HF_HUB_CACHE=build/transcription/hub-cache hf download ggerganov/whisper.cpp ggml-small.en-q5_1.bin --local-dir build/transcription
	env HF_HUB_DISABLE_IMPLICIT_TOKEN=1 HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_XET=1 HF_HUB_CACHE=build/transcription/hub-cache hf download ggml-org/whisper-vad ggml-silero-v6.2.0.bin --local-dir build/transcription
	printf '%s  %s\n' \
		a4d4a0768075e13cfd7e19df3ae2dbc4a68d37d36a7dad45e8410c9a34f8c87e build/transcription/ggml-base.en-q8_0.bin \
		bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30 build/transcription/ggml-small.en-q5_1.bin \
		2aa269b785eeb53a82983a20501ddf7c1d9c48e33ab63a41391ac6c9f7fb6987 build/transcription/ggml-silero-v6.2.0.bin | sha256sum --check

# Prefer the ATCO2 fine-tune on installations that have converted it.
transcription-setup-atco2: transcription-setup
	bash scripts/setup-atco2-transcription.sh "$(PYTHON)"

transcription-setup-cuda:
	env GGML_CUDA=1 CUDACXX="$(CUDA_HOME)/bin/nvcc" \
		CMAKE_ARGS="-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=$(CUDA_ARCHITECTURES)" \
		LD_LIBRARY_PATH="$(CUDA_HOME)/lib64$${LD_LIBRARY_PATH:+:$$LD_LIBRARY_PATH}" \
		uv --cache-dir build/transcription/uv-cache-cuda pip install --python "$(PYTHON)" \
		--target build/transcription/python-cuda --no-binary pywhispercpp pywhispercpp==1.5.1
	uv --cache-dir build/transcription/uv-cache pip install --python "$(PYTHON)" \
		--target build/transcription/link-tools --only-binary :all: patchelf==0.19.3.0
	@# The source build embeds build cache paths in the installed ELF libraries.
	@set -e; \
	trap 'rm -f -- "$$temporary"' EXIT; \
	for library in build/transcription/python-cuda/_pywhispercpp*.so build/transcription/python-cuda/lib*.so*; do \
		temporary=$$(mktemp "$$library.XXXXXXXX"); \
		cp --preserve=mode -- "$$library" "$$temporary"; \
		build/transcription/link-tools/bin/patchelf --force-rpath --set-rpath '$$ORIGIN:$(CUDA_HOME)/lib64' "$$temporary"; \
		mv -- "$$temporary" "$$library"; \
	done
