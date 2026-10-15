#!/usr/bin/env bash

# Set desired version to be installed
DOCKER_USER="goaschris"  # couldnt work out where to place this var
VERSION="${VERSION:-1.4.5}"
GITHUB_REPOSITORY=${GITHUB_REPOSITORY:-MithalAS/blueOS}
DOCKER_USER=${DOCKER_USER:-$(echo $GITHUB_REPOSITORY | cut -d'/' -f1 | tr '[:upper:]' '[:lower:]')}
REMOTE="${REMOTE:-https://raw.githubusercontent.com/${GITHUB_REPOSITORY}}"
ROOT="$REMOTE/$VERSION"

alias curl="curl --retry 6 --max-time 15 --retry-all-errors --retry-delay 20 --connect-timeout 60"

# Additional options
DO_BOARD_CONFIG=1 # default to do the board config
RUNNING_IN_CI=0 # default to not running CI mode/docker-in-docker

usage_help()
{
    cat <<EOF
BlueOS Installer
Usage: install.sh [options]

Options:
    --help                  Show this help
    --skip-board-config     Skip the board-specific configuration.
                            Useful if you are not using Linux ArduPilot.
    --ci-run                Used for building images in CI
EOF
}

get_options()
{
    while [[ $# -gt 0 ]]
    do
        opt="$1"
        case $opt in
            --help)
                usage_help
                exit
                ;;
            --skip-board-config)
                shift
                DO_BOARD_CONFIG=0
                ;;
            --ci-run)
                shift
                RUNNING_IN_CI=1
                ;;
        esac
    done
}
get_options "$@"

# Exit immediately if a command exits with a non-zero status
set -e

# Enable command trace when running over CI
if [ $RUNNING_IN_CI -eq 1 ]
then
    set -x
fi

# Check if the script is running in a supported architecture
SUPPORTED_ARCHITECTURES=(
  "armhf" # Pi, Pi2, Pi3, Pi4
  "armv7" # Pi2, Pi3, Pi4
  "armv7l" # Pi2, Pi3, Pi4 (Raspberry Pi OS Bullseye)
  "aarch64" # Pi3, Pi4
)
ARCHITECTURE="$(uname -m)"
[[ ! "${SUPPORTED_ARCHITECTURES[*]}" =~ $ARCHITECTURE ]] && (
    echo "Invalid architecture: $ARCHITECTURE"
    echo "Supported architectures: ${SUPPORTED_ARCHITECTURES[*]}"
    exit 1
)

# Check if the script is running as root
[[ $EUID != 0 ]] && echo "Script must run as root."  && exit 1

echo "Checking if network and remote are available: $ROOT"
curl -fsSL --silent $ROOT/install/install.sh 1> /dev/null || (
    echo "Remote is not available or install.sh does not exist: ${ROOT}"
    exit 1
)

# Must run before the board configuration: do_legacy inserts dtoverlay=vc4-fkms-v3d right below [pi4],
# and the board lines must stay above it or the first boot navigator patch reorders them and reboots.
command -v raspi-config && (
    echo "Running in a Raspberry."
    if [ $(lsb_release -sc) == "bullseye" ];
    then
        raspi-config nonint get_legacy 1> /dev/null && (
            echo "Enabling legacy camera support."
            raspi-config nonint do_legacy 0
        )
    else
        echo "Not on bullseye - no need to enable legacy camera support"
    fi
)

# Detect CPU and do necessary hardware configuration for each supported hardware
if [ $DO_BOARD_CONFIG -eq 1 ]
then
    echo "Starting hardware configuration."
    curl -fsSL "$ROOT/install/boards/configure_board.sh" | bash
else
    echo "Skipping hardware configuration"
fi

echo "Configure journald."
curl -fsSL "$ROOT/install/configs/journald.conf" -o /etc/systemd/journald.conf

# There are systems where rfkill does not exist, like SBC without wifi/BT
command -v rfkill && (
    echo "Checking for blocked wifi and bluetooth."
    rfkill unblock all
)

# Get the number of free blocks and the block size in bytes, and calculate the value in MB
get_available_space_mb()
{
    local free_blocks block_size
    free_blocks=$(stat -f / --format="%a")
    block_size=$(stat -f / --format="%S")
    echo $(( free_blocks * block_size / (1024 * 1024) ))
}

echo "Checking for available space."
NECESSARY_SPACE_MB=1024
AVAILABLE_SPACE_MB=$(get_available_space_mb)

echo "Available space: ${AVAILABLE_SPACE_MB}MB, required: ${NECESSARY_SPACE_MB}MB"
echo "Attempting to free up disk space..."

[ -d /var/cache/apt ] && (
    echo "Cleaning ($(du -sh /var/cache/apt))"
    apt-get clean 2>/dev/null || true
)

[ -d /var/lib/apt/lists ] && (
    echo "Cleaning ($(du -sh /var/lib/apt/lists))"
    rm -rf /var/lib/apt/lists/* 2>/dev/null || true
)

[ -d /usr/share/locale ] && (
    echo "Cleaning not english files ($(du -sh /usr/share/locale))"
    find /usr/share/locale -mindepth 1 -maxdepth 1 -type d ! -name 'en*' -exec rm -rf {} \; 2>/dev/null || true
)

echo "Disk cleanup complete."
AVAILABLE_SPACE_MB=$(get_available_space_mb)
echo "Available space after cleanup: ${AVAILABLE_SPACE_MB}MB"

(( AVAILABLE_SPACE_MB < NECESSARY_SPACE_MB )) && (
    echo "Not enough free space to install blueos, at least ${NECESSARY_SPACE_MB}MB required"
    exit 1
)

# Check iptables
iptables -v 2>&1 | grep -q "Failed to initialize nft" && (
    echo "iptables command failed. Be sure to fix it before running again."
    echo "Note: If you are running ubuntu or debian, maybe the following command will fix the issue:"
    echo "$ sudo update-alternatives --set iptables /usr/sbin/iptables-legacy"
    exit 1
)

# Check for docker and install it if not found
echo "Checking for docker."
## Docker uses VERSION environment variable to set the docker version,
## We unset this variable for this command to avoid conflicts with blueos version
docker --version || curl -fsSL https://get.docker.com | env -u VERSION sh || (
    echo "Failed to start docker, something may be wrong."
    if [ $RUNNING_IN_CI -ne 1 ]
    then
        exit 1
    fi
    echo "Running in CI is enabled, trying dind."
)

systemctl enable docker

# Docker 29+ defaults to the containerd image store (containerd-snapshotter=true).
# That store breaks BlueOS installation, the booted docker.service talks to the
# system containerd (a different data-root), so images baked into the image during
# the build are invisible at runtime;
mkdir -p /etc/docker
cat <<'EOF' > /etc/docker/daemon.json
{
    "features": {
        "containerd-snapshotter": false
    }
}
EOF

if [ $RUNNING_IN_CI -eq 1 ]
then

    # Download Docker-in-Docker scripts
    # This is used to allow running dockers from within other dockers, as this scripts usually runs in a docker in CI.
    DIND_COMMIT="52379fa76dee07ca038624d639d9e14f4fb719ff"
    curl -fL -o /usr/local/bin/dind "https://raw.githubusercontent.com/moby/moby/${DIND_COMMIT}/hack/dind" && chmod +x /usr/local/bin/dind

    addgroup --system dockremap && \
    adduser --system --ingroup dockremap dockremap && \
    echo 'dockremap:165536:65536' >> /etc/subuid && \
    echo 'dockremap:165536:65536' >> /etc/subgid

    dind dockerd $DOCKER_EXTRA_OPTS &
      # A daemon that can't start would otherwise hang the install forever
      SECONDS=0
      while(! docker info > /dev/null 2>&1); do
        if [ $SECONDS -ge 120 ]; then
          echo "==> The Docker daemon did not come online in 120 seconds."
          exit 1
        fi
        echo "==> Waiting for the Docker daemon to come online..."
        sleep 1
      done
    alias docker=dind
fi

sudo usermod -aG docker $USER

# Stop and remove all docker if NO_CLEAN is not defined
test $NO_CLEAN || (
    # Check if there is any docker installed
    [[ $(docker ps -a -q) ]] && (
        echo "Stopping running dockers."
        docker stop $(docker ps -a -q)

        echo "Removing dockers."
        docker rm $(docker ps -a -q)
        docker image prune -af
    ) || true
)


# Start installing necessary files and system configuration
echo "Going to install BlueOS version ${VERSION}."

echo "Downloading and installing udev rules."
curl -fsSL $ROOT/install/udev/52-usb.rules -o "/etc/udev/rules.d/52-usb.rules"
curl -fsSL $ROOT/install/udev/100.autopilot.rules -o /etc/udev/rules.d/100.autopilot.rules
curl -fsSL $ROOT/install/udev/110.usb-power.rules -o /etc/udev/rules.d/110.usb-power.rules

if [ -f /etc/dhcpcd.conf ]
then
    echo "Disabling automatic Link-local configuration in dhcpd.conf."
    # delete line if it already exists
    sed -i '/noipv4ll/d' /etc/dhcpcd.conf
    # add noipv4ll
    sed -i '$ a noipv4ll' /etc/dhcpcd.conf
else
    echo "Not modifying /etc/dhcpcd.conf - file does not exist"
fi

echo "Downloading bootstrap"
BLUEOS_BOOTSTRAP="$DOCKER_USER/blueos-bootstrap:$VERSION" # Use current version
BLUEOS_CORE="$DOCKER_USER/blueos-core:$VERSION" # We don't have a stable tag yet
BLUEOS_FACTORY="$DOCKER_USER/blueos-core:factory" # used for "factory reset"

if [ -n "$LOCAL_IMAGES_DIR" ]
then
    # Images built by the CI run are used as they are, instead of what is published under $VERSION
    if ! compgen -G "$LOCAL_IMAGES_DIR/*.tar" > /dev/null
    then
        echo "LOCAL_IMAGES_DIR is set but has no image archives: $LOCAL_IMAGES_DIR" >&2
        exit 1
    fi
    for image_archive in "$LOCAL_IMAGES_DIR"/*.tar
    do
        load_output=$(docker load -i "$image_archive")
        echo "$load_output"
        for loaded in $(echo "$load_output" | sed -n 's/^Loaded image: //p')
        do
            case "$loaded" in
                */blueos-core:*) docker image tag "$loaded" $BLUEOS_CORE ;;
                */blueos-bootstrap:*) docker image tag "$loaded" $BLUEOS_BOOTSTRAP ;;
            esac
            # The other tags of the build would show up as versions in the version chooser. The archive of a
            # master build already carries the $VERSION tag, which has to stay.
            [[ "$loaded" == "$BLUEOS_CORE" || "$loaded" == "$BLUEOS_BOOTSTRAP" ]] || docker image rm "$loaded"
        done
    done
else
    docker pull $BLUEOS_BOOTSTRAP
    docker pull $BLUEOS_CORE
fi

# Set up default extensions
curl -fsSL $ROOT/install/kraken/set_default_extensions.sh | bash

# Use current release version for factory fallback
docker image tag $BLUEOS_CORE $BLUEOS_FACTORY

# Create blueos-bootstrap container
docker create \
    -t \
    --restart unless-stopped \
    --name blueos-bootstrap \
    --net=host \
    -v $HOME/.config/blueos/bootstrap:/root/.config/bootstrap \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v /var/logs/blueos:/var/logs/blueos \
    -e BLUEOS_CONFIG_PATH=$HOME/.config/blueos \
    $BLUEOS_BOOTSTRAP

# Ensure docker can run without sudo
groupadd docker || true
usermod -aG docker pi || true

# Create service to start blueos-bootstrap container on boot
curl -fsSL "$ROOT/install/configs/blueos.service" -o /etc/systemd/system/blueos.service
systemctl start blueos
systemctl enable blueos

# Configure network settings
## This should be after everything, otherwise network problems can happen
echo "Starting network configuration."
curl -fsSL $ROOT/install/network/avahi.sh | bash

# Following https://systemd.io/BUILDING_IMAGES/
echo "Restarting machine-id."
rm -rf /etc/machine-id /var/lib/dbus/machine-id
# The file needs to exist for docker to bind
## if /etc/machine-id does not exist, this is a first boot. During early boot, systemd will write "uninitialized\n"
## to this file and overmount a temporary file which contains the actual machine ID.
## Later (after first-boot-complete.target has been reached), the real machine ID will be written to disk.
## If /etc/machine-id contains the string "uninitialized", a boot is also considered the first boot. The same mechanism as above applies.
echo "uninitialized" > /etc/machine-id
echo "Restarting random-seeds."
rm -rf /var/lib/systemd/random-seed /loader/random-seed

echo "creating dns link"
if [ ! -e /etc/resolv.conf.host ]; then
    sudo ln /etc/resolv.conf /etc/resolv.conf.host
fi

echo "disabling NetworkManager-wait-online.service"
systemctl disable NetworkManager-wait-online.service || true

# Raspberry Pi OS runs dhcpcd with -w via this drop-in, so network-online.target
# waits for a lease. docker.service waits on that target, and tethered vehicles
# have no DHCP server on eth0. Keep in sync with remove_dhcpcd_wait().
# Only Bullseye ships this drop-in. Drop this once we no longer support Bullseye.
echo "Removing dhcpcd wait for network at boot."
rm -f /etc/systemd/system/dhcpcd.service.d/wait.conf

echo "Architecture: $ARCHITECTURE"

# Default to the v7l+ build (32-bit Raspberry Pi). For aarch64 we'll override below.
KERNEL_BASE_VERSION="5.10.110-rem-a892238df-v7l+"
KERNEL_COMPILE_BASE="rem-a892238df-1"
OVERLAY_SPI1="spi1-3cs.dtbo"
OVERLAY_XRM="xrm117x-i2c6.dtbo"
STATUS_FILE="$HOME/kernel_install_status.txt"

# Set architecture-specific variables
if [ "$ARCHITECTURE" = "armv7l" ] || [ "$ARCHITECTURE" = "armv7" ] || [ "$ARCHITECTURE" = "armhf" ]; then
    echo "Installing armv7l/armv7/armhf kernel" >> "$STATUS_FILE" # linux-image-5.10.110-rem-a892238df-v7l+_5.10.110-rem-a892238df-1_armhf.deb
    KERNEL_ARCH_SUFFIX="armhf"
    CONFIG_TXT_PATH="/boot/config.txt"
    OVERLAY_PATH="/boot/overlays"
elif [ "$ARCHITECTURE" = "aarch64" ]; then
    echo "Installing aarch64 kernel" >> "$STATUS_FILE" # linux-image-5.10.110-rem-a892238df-v8+_5.10.110-rem-a892238df-1_arm64.deb
    KERNEL_ARCH_SUFFIX="arm64"
    CONFIG_TXT_PATH="/boot/firmware/config.txt"
    OVERLAY_PATH="/boot/firmware/overlays"
    # Use the v8+ base name for 64-bit kernel packages
    KERNEL_BASE_VERSION="5.10.110-rem-a892238df-v8+"
else
    echo "Unsupported architecture: $ARCHITECTURE for kernel installation, SKIPPING!" >> "$STATUS_FILE"
    SKIP_KERNEL_INSTALL=1
fi

# Now that `KERNEL_BASE_VERSION` may have been adjusted for the architecture,
# compute variables that depend on it.
KERNEL_VERSION="${KERNEL_BASE_VERSION}_5.10.110"
KERNEL_IMAGE_NAME="vmlinuz-${KERNEL_BASE_VERSION}"
KERNEL_OVERLAY_SRC_DIR="/usr/lib/linux-image-${KERNEL_BASE_VERSION}/overlays"

if [ -z "$SKIP_KERNEL_INSTALL" ]; then
    KERNEL_DEB_FILENAME="linux-image-${KERNEL_VERSION}-${KERNEL_COMPILE_BASE}_${KERNEL_ARCH_SUFFIX}.deb"

    echo "Installing kernel version ${KERNEL_VERSION} with compile base ${KERNEL_COMPILE_BASE} and arch ${KERNEL_ARCH_SUFFIX}."

    # Try to download the kernel package from a tag first, then from a branch (heads) as a fallback.
    # PR builds serve scripts locally but fetch kernels from the PR's head repository and branch.
    KERNEL_REMOTE="${KERNEL_REMOTE:-$REMOTE}"
    KERNEL_REF="${KERNEL_REF:-$VERSION}"
    KERNEL_URL_TAGS="${KERNEL_REMOTE}/refs/tags/${KERNEL_REF}/${KERNEL_DEB_FILENAME}"
    KERNEL_URL_HEADS="${KERNEL_REMOTE}/refs/heads/${KERNEL_REF}/${KERNEL_DEB_FILENAME}"

    echo "Attempting to download kernel package (tags then heads)" >> "$STATUS_FILE"
    if wget -q -O "${KERNEL_DEB_FILENAME}" "$KERNEL_URL_TAGS"; then
        echo "Downloaded kernel package from tags: ${KERNEL_URL_TAGS}" >> "$STATUS_FILE"
    elif wget -q -O "${KERNEL_DEB_FILENAME}" "$KERNEL_URL_HEADS"; then
        echo "Downloaded kernel package from heads: ${KERNEL_URL_HEADS}" >> "$STATUS_FILE"
    else
        {
            echo "Failed to download kernel package from both tags and heads:"
            echo "  tried: ${KERNEL_URL_TAGS}"
            echo "  tried: ${KERNEL_URL_HEADS}"
            echo "Aborting kernel installation."
        } | tee -a "$STATUS_FILE" >&2
        exit 1
    fi

    if sudo dpkg -i "${KERNEL_DEB_FILENAME}"; then
        echo "Kernel package installed successfully." >> "$STATUS_FILE"
    else
        echo "Kernel package installation failed." | tee -a "$STATUS_FILE" >&2
        exit 1
    fi

    echo "Copy overlays (dtbo)" >> "$STATUS_FILE"
    sudo cp "${KERNEL_OVERLAY_SRC_DIR}/${OVERLAY_SPI1}" "$OVERLAY_PATH/${OVERLAY_SPI1}"
    sudo cp "${KERNEL_OVERLAY_SRC_DIR}/${OVERLAY_XRM}" "$OVERLAY_PATH/${OVERLAY_XRM}"

    if [ "$ARCHITECTURE" = "aarch64" ]; then
        echo "Copying 64bit kernel to firmware" >> "$STATUS_FILE"
        sudo cp "/boot/${KERNEL_IMAGE_NAME}" "/boot/firmware/${KERNEL_IMAGE_NAME}"
    fi

    echo "Updating kernel entry in $CONFIG_TXT_PATH" >> "$STATUS_FILE"
    KERNEL_LINE="kernel=${KERNEL_IMAGE_NAME}"

    # If kernel= line exists, replace it. If not, append the correct one.
    if grep -q "^kernel=" "$CONFIG_TXT_PATH"; then
        sudo sed -i "s/^kernel=.*/$KERNEL_LINE/" "$CONFIG_TXT_PATH"
    else
        echo "$KERNEL_LINE" | sudo tee -a "$CONFIG_TXT_PATH" >> /dev/null
    fi

    echo "Add additional config entries (arm_64bit)"
    # The grep -qxF ... || echo ... | sudo tee -a ... ensures the line is present only once in the config file.
    if [ "$ARCHITECTURE" = "aarch64" ]; then
        LINE="arm_64bit=1"
        grep -qxF "$LINE" "$CONFIG_TXT_PATH" || echo "$LINE" | sudo tee -a "$CONFIG_TXT_PATH"
    fi
fi

# Keep user experiments outside the managed config and load them after every installer setting.
if [ -f /boot/firmware/config.txt ]; then
    CUSTOM_BOOT_PATH=/boot/firmware
elif [ -f /boot/config.txt ] && ! head -n 1 /boot/config.txt | grep -qx "DO NOT EDIT THIS FILE"; then
    CUSTOM_BOOT_PATH=/boot
else
    echo "No mounted boot configuration; refusing to install custom overrides into a missing file or boot stub." >&2
    exit 1
fi
sudo touch "$CUSTOM_BOOT_PATH/blueos-custom.txt"
if ! grep -qxF "include blueos-custom.txt" "$CUSTOM_BOOT_PATH/config.txt"; then
    printf '\n[all]\ndtoverlay=\ninclude blueos-custom.txt\n' | sudo tee -a "$CUSTOM_BOOT_PATH/config.txt" > /dev/null
fi

echo "Installation finished successfully."
echo "You can access after the reboot:"
echo "- The computer webpage: http://blueos-avahi.local"
echo "- The ssh client: $USER@blueos-avahi.local"
echo "System will reboot in 10 seconds."
sleep 10 && reboot
