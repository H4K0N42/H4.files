{ lib, pkgs, ... }:
let
  discardWrites = false;

  ssd = "/dev/disk/by-id/nvme-E15-1TB-PHISON-SSD-B47R_BE80071C1AD900181587";
  state = "/var/lib/windows-vm";

  yttrium = pkgs.fetchurl {
    url = "https://github.com/arehnman/yttrium-virtio-gpu/releases/download/yttrium-experimental-2026-11-02/yttrium-viogpu3d-experimental-2026-11-02.zip";
    hash = "sha256-10D3SSFd5esV8FWw8iOMSACyOFlg3aRQUhuVd7Nd3Ic=";
  };

  wdk =
    name: version: hash:
    pkgs.fetchurl {
      url = "https://api.nuget.org/v3-flatcontainer/${name}/${version}/${name}.${version}.nupkg";
      inherit hash;
    };

  # With the released DLL, the desktop of a remote session crashes as soon as the GPU draws it.
  yttriumD3d = pkgs.pkgsCross.mingw-msvcrt-x86_64.stdenv.mkDerivation {
    pname = "yttrium-d3d";
    version = "2026-11-02";
    src = pkgs.fetchFromGitHub {
      owner = "arehnman";
      repo = "virtio-win-mesa";
      rev = "76c095bbbd875fda21e55c69d9e1eed56980d956";
      hash = "sha256-JEut6dJFeyI/UCPxC/qHqbtxDI3fUPo2jQyOQf8kkMM=";
    };
    patches = [ ../../../../vibes/windows-vm/yttrium-rdp.patch ];
    nativeBuildInputs = with pkgs.buildPackages; [
      bison
      flex
      glslang
      meson
      ninja
      pkg-config
      (python3.withPackages (python: [
        python.mako
        python.packaging
        python.pyyaml
      ]))
      unzip
    ];
    buildInputs = [ pkgs.pkgsCross.mingw-msvcrt-x86_64.windows.pthreads ];
    postPatch = ''
      patchShebangs .
      unzip -qojj ${
        wdk "microsoft.windows.wdk.x64" "10.0.26100.6584"
          "sha256-w5PQPftkC1yS9UazL2dw72jNOq9pGVbn1m2OLCihtV4="
      } \
        'c/Include/*/um/d3d1*' 'c/Include/*/um/d3dumddi.h' 'c/Include/*/shared/d3dkmddi.h' -d include
      unzip -qojj ${
        wdk "microsoft.windows.sdk.cpp" "10.0.26100.9457"
          "sha256-HIszKrukAoCIgN26TXDmY/g03tRM9HcaLBkelIXnzc0="
      } \
        'c/Include/*/shared/d3dkmdt.h' 'c/Include/*/shared/d3dkmthk.h' 'c/Include/*/shared/d3dukmdt.h' \
        'c/Include/*/um/dxgiddi.h' 'c/Include/*/um/dxmini.h' -d include
    '';
    mesonBuildType = "release";
    mesonAutoFeatures = "auto";
    mesonFlags = [
      "-Db_ndebug=true"
      "-Dgallium-drivers=virgl"
      "-Dgallium-yttrium=true"
      "-Dgallium-d3d10umd=true"
      "-Dgallium-d3d10-dll-name=viogpu_d3d10"
      "-Dvulkan-drivers="
      "-Dzlib=disabled"
      "-Dllvm=disabled"
      "-Dc_std=c11"
    ];
    env.NIX_CFLAGS_LINK = "-static -static-libgcc -static-libstdc++";
    ninjaFlags = [ "src/gallium/targets/d3d10umd/viogpu_d3d10.dll" ];
    installPhase = ''
      install -D src/gallium/targets/d3d10umd/viogpu_d3d10.dll -t $out
      $STRIP $out/viogpu_d3d10.dll
    '';
    dontFixup = true;
  };

  # Yttrium publishes the private key of its certificate, so trusting it would let anyone sign
  # software for this Windows. Sign with a key that is gone after the build instead.
  agent = pkgs.pkgsCross.mingw-msvcrt-x86_64.rustPlatform.buildRustPackage {
    name = "windows-vm-agent";
    src = ../../../../vibes/windows-vm/agent;
    cargoLock.lockFile = ../../../../vibes/windows-vm/agent/Cargo.lock;
    doCheck = false;
  };

  guestTools =
    pkgs.runCommand "windows-vm-tools.iso"
      {
        nativeBuildInputs = [
          pkgs.unzip
          pkgs.openssl
          pkgs.osslsigncode
          pkgs.python3Minimal
          pkgs.xorriso
          pkgs.dos2unix
        ];
      }
      ''
        unzip -q ${yttrium} 'Install_Debug/Win11/amd64/*' -x '*.pdb'
        mkdir iso
        mv Install_Debug/Win11/amd64 iso/driver
        # Windows only replaces an installed driver with a newer one.
        sed 's/^\(DriverVer.*\)\.1\r$/\1.6\r/' iso/driver/viogpu3d.inf > viogpu3d.inf
        ! cmp -s viogpu3d.inf iso/driver/viogpu3d.inf
        replace() {
          python3 ${../../../../vibes/windows-vm/catalog.py} iso/driver/viogpu3d.cat "iso/driver/$2" "$1"
          cp "$1" "iso/driver/$2"
        }
        replace viogpu3d.inf viogpu3d.inf
        replace ${yttriumD3d}/viogpu_d3d10.dll x64/viogpu_d3d10_x64.dll
        python3 ${../../../../vibes/windows-vm/refresh.py} iso/driver/viogpu3d.sys viogpu3d.sys
        replace viogpu3d.sys viogpu3d.sys
        for arch in x64 x86; do
          python3 ${../../../../vibes/windows-vm/opaque.py} iso/driver/$arch/viogpu_wgl_$arch.dll viogpu_wgl.dll
          replace viogpu_wgl.dll $arch/viogpu_wgl_$arch.dll
        done
        for driver in NetKVM viostor vioserial vioinput; do
          mkdir iso/''${driver,,}
          cp ${pkgs.virtio-win}/$driver/w11/amd64/* iso/''${driver,,}/
        done
        rm iso/*/*.pdb
        cp -r ${pkgs.win-spice}/amd64/vdagent iso/vdagent
        cp ${../../../../vibes/windows-vm/guest}/* iso/
        cp ${agent}/bin/windows-vm-agent.exe iso/agent.exe
        chmod -R u+w iso
        unix2dos -q iso/*.cmd iso/*.ps1

        openssl req -x509 -newkey rsa:3072 -nodes -days 3650 -subj "/CN=windows-vm driver" \
          -addext "basicConstraints=critical,CA:FALSE" -addext "keyUsage=critical,digitalSignature" \
          -addext "extendedKeyUsage=codeSigning" -keyout key.pem -out cert.pem
        openssl x509 -in cert.pem -outform der -out iso/driver.cer
        for file in viogpu3d.sys viogpu3d.cat; do
          osslsigncode sign -h sha256 -certs cert.pem -key key.pem -in iso/driver/$file -out signed
          mv signed iso/driver/$file
        done
        xorriso -as mkisofs -quiet -V WINDOWS-VM -J -joliet-long -r -o $out iso
      '';

  # KVM on Intel makes all graphics memory of a guest cached, while the host maps it uncached. Without
  # this option the picture is full of stale lines. It is off by default and libvirt cannot set it.
  # Memory of the type memfd is not aligned for huge pages, shared memory of the type ram is.
  qemu = pkgs.writeShellScript "windows-vm-qemu" ''
    args=() previous=
    for arg; do
      if [ "$previous $arg" = "-accel kvm" ]; then arg+=,honor-guest-pat=on; fi
      args+=("''${arg/memory-backend-memfd/memory-backend-ram}")
      previous=$arg
    done
    exec /run/libvirt/nix-emulators/qemu-system-x86_64 "''${args[@]}"
  '';

  domain = pkgs.writeText "windows.xml" ''
    <domain type='kvm' xmlns:qemu='http://libvirt.org/schemas/domain/qemu/1.0'>
      <name>windows</name>
      <uuid>6f0c1a52-3f0e-4c0b-9a57-2b7d3b0f9d11</uuid>
      <memory unit='GiB'>12</memory>
      <memoryBacking>
        <source type='memfd'/>
        <access mode='shared'/>
      </memoryBacking>
      <vcpu>12</vcpu>
      <iothreads>1</iothreads>
      <os>
        <type arch='x86_64' machine='q35'>hvm</type>
        <loader readonly='yes' type='pflash' format='raw'>/run/libvirt/nix-ovmf/edk2-x86_64-code.fd</loader>
        <nvram template='/run/libvirt/nix-ovmf/edk2-i386-vars.fd' templateFormat='raw' format='raw'>${state}/nvram.fd</nvram>
      </os>
      <features>
        <acpi/>
        <apic/>
        <hyperv mode='custom'>
          <relaxed state='on'/>
          <vapic state='on'/>
          <spinlocks state='on' retries='8191'/>
          <vpindex state='on'/>
          <runtime state='on'/>
          <synic state='on'/>
          <stimer state='on'/>
          <frequencies state='on'/>
          <tlbflush state='on'/>
          <ipi state='on'/>
        </hyperv>
        <vmport state='off'/>
      </features>
      <cpu mode='host-passthrough' check='none' migratable='off'>
        <topology sockets='1' dies='1' cores='6' threads='2'/>
        <feature policy='disable' name='vmx'/>
      </cpu>
      <clock offset='localtime'>
        <timer name='rtc' tickpolicy='catchup'/>
        <timer name='pit' tickpolicy='delay'/>
        <timer name='hpet' present='no'/>
        <timer name='hypervclock' present='yes'/>
      </clock>
      <pm>
        <suspend-to-mem enabled='no'/>
        <suspend-to-disk enabled='no'/>
      </pm>
      <devices>
        <emulator>${qemu}</emulator>
        <disk type='file' device='disk'>
          <driver name='qemu' type='raw'/>
          <source file='${state}/esp.img'/>
          <target dev='sda' bus='sata' rotation_rate='1'/>
          <boot order='1'/>
        </disk>
        ${
          if discardWrites then
            ''
              <disk type='file' device='disk'>
                <driver name='qemu' type='qcow2' cache='none' io='native' discard='unmap' iothread='1'/>
                <source file='${state}/test/disk.qcow2'/>
            ''
          else
            ''
              <disk type='block' device='disk'>
                <driver name='qemu' type='raw' cache='none' io='native' discard='unmap' iothread='1'/>
                <source dev='${ssd}'/>
            ''
        }
          <target dev='vda' bus='virtio'/>
          <boot order='2'/>
        </disk>
        <disk type='file' device='cdrom'>
          <driver name='qemu' type='raw'/>
          <source file='${guestTools}'/>
          <target dev='sdc' bus='sata'/>
          <readonly/>
        </disk>
        <controller type='usb' model='qemu-xhci'/>
        <interface type='network'>
          <mac address='52:54:00:77:69:6e'/>
          <source network='default'/>
          <model type='virtio'/>
        </interface>
        <input type='mouse' bus='virtio'/>
        <tpm model='tpm-crb'>
          <backend type='emulator' version='2.0'/>
        </tpm>
        <graphics type='spice'>
          <listen type='none'/>
          <gl enable='yes' rendernode='/dev/dri/renderD128'/>
        </graphics>
        <channel type='spicevmc'>
          <target type='virtio' name='com.redhat.spice.0'/>
        </channel>
        <channel type='spiceport'>
          <source channel='org.windows-vm.windows'/>
          <target type='virtio' name='org.windows-vm.windows'/>
        </channel>
        <channel type='spiceport'>
          <source channel='org.windows-vm.mouse'/>
          <target type='virtio' name='org.windows-vm.mouse'/>
        </channel>
        <sound model='ich9'/>
        <audio id='1' type='spice'/>
        <video>
          <model type='virtio' heads='1' primary='yes'>
            <acceleration accel3d='yes'/>
          </model>
        </video>
        <memballoon model='none'/>
      </devices>
      <qemu:commandline>
        <qemu:arg value='-global'/>
        <qemu:arg value='virtio-vga-gl.blob=true'/>
        <qemu:arg value='-global'/>
        <qemu:arg value='virtio-vga-gl.venus=true'/>
        <qemu:arg value='-global'/>
        <qemu:arg value='virtio-vga-gl.hostmem=4G'/>
      </qemu:commandline>
    </domain>
  '';

  # Linux and Windows must never use the SSD at the same time. The units are masked while the VM
  # runs because a system switch would otherwise mount it again.
  hook = pkgs.writeShellApplication {
    name = "windows-vm-hook";
    runtimeInputs = with pkgs; [
      coreutils
      e2fsprogs
      findutils
      gnugrep
      python3Minimal
      qemu_kvm
      systemd
      util-linux
    ];
    text = ''
      [ "$1" = windows ] || exit 0
      units=(mnt-ssd.automount mnt-ssd.mount)
      unused() {
        python3 -c 'import os, sys; os.open(sys.argv[1], os.O_RDONLY | os.O_EXCL)' ${ssd}
      }

      # Sandboxes like the one of Steam keep a copy of the mount that unmounting does not reach.
      users() {
        local device pid
        device=$(lsblk -nro MAJ:MIN ${ssd} | paste -sd '|')
        for pid in /proc/[0-9]*; do
          if grep -qsE " ($device) " "$pid/mountinfo" && ! findmnt /mnt/ssd -t noautofs >/dev/null ||
            [ -n "$(find "$pid/fd" "$pid/cwd" -lname '/mnt/ssd*' 2>/dev/null)" ]; then
            cat "$pid/comm" 2>/dev/null || true
          fi
        done | sort -u | paste -sd ' '
      }

      case "$2" in
        prepare)
          ${lib.optionalString discardWrites ''
            written=
            if systemctl is-active --quiet "''${units[@]}"; then written=1; fi
          ''}
          # The mount has to go first: stopping the automount detaches a busy mount lazily, which
          # hides it while the file system stays in use. An exclusive open still notices that.
          for try in {1..5}; do
            if systemctl stop mnt-ssd.mount && systemctl stop mnt-ssd.automount &&
              systemctl mask --runtime "''${units[@]}" && unused; then
              break
            fi
            users=$(users)
            systemctl unmask --runtime "''${units[@]}"
            systemctl start mnt-ssd.automount
            if [ "$try" = 5 ]; then
              echo "/mnt/ssd wird noch benutzt: ''${users:-unbekannt}" >&2
              exit 1
            fi
            sleep 1
          done
          ${lib.optionalString discardWrites ''
            cd ${state}
            mkdir -p test
            if [ -n "$written" ] || [ ! -e test.fs ]; then
              if mountpoint -q test; then umount test; fi
              rm -f test.fs
              truncate -s 15G test.fs
              mkfs.ext4 -q -m 0 test.fs
            fi
            mountpoint -q test || mount -o loop test.fs test
            [ -e test/disk.qcow2 ] || qemu-img create -q -f qcow2 -F raw -b ${ssd} test/disk.qcow2
          ''}
          ${lib.optionalString (!discardWrites) ''
            if mountpoint -q ${state}/test; then umount ${state}/test; fi
            rm -f ${state}/test.fs
          ''}
          ;;
        started)
          systemctl start --no-block windows-vm-share
          ;;
        release)
          systemctl stop windows-vm-share || true
          systemctl unmask --runtime "''${units[@]}"
          ${lib.optionalString (!discardWrites) "systemctl start mnt-ssd.automount"}
          ;;
      esac
    '';
  };

  share = pkgs.writeShellApplication {
    name = "windows-vm-share";
    runtimeInputs = with pkgs; [
      cifs-utils
      gawk
      libvirt
      netcat
      util-linux
    ];
    text = ''
      options=username=Hagen,password=,vers=3.1.1,uid=1000,gid=100,file_mode=0770,dir_mode=0770,noperm,soft,echo_interval=5
      while true; do
        if findmnt -t cifs /mnt/ssd >/dev/null; then
          # A shutdown from inside Windows comes without a warning, so nothing may stay unwritten for long.
          timeout 10 sync -f /mnt/ssd || true
        else
          ip=$(virsh -c qemu:///system domifaddr windows | awk '/ipv4/ { sub("/.*", "", $4); print $4; exit }') || ip=
          if [ -n "$ip" ] && nc -z -w 1 "$ip" 445; then
            mount -t cifs -o "$options${lib.optionalString discardWrites ",ro"}" "//$ip/ssd" /mnt/ssd || true
          fi
        fi
        sleep 3
      done
    '';
  };

  unshare = pkgs.writeShellApplication {
    name = "windows-vm-unshare";
    runtimeInputs = with pkgs; [
      coreutils
      netcat
      systemd
      util-linux
    ];
    text = ''
      source=$(findmnt -nro SOURCE -t cifs /mnt/ssd) || exit 0
      ip=''${source#//}
      if nc -z -w 1 "''${ip%%/*}" 445; then
        timeout 10 sync -f /mnt/ssd || true
        umount /mnt/ssd || umount -l /mnt/ssd
      else
        # The mount disappears at once, but umount then waits for the answer of a Windows that is already gone.
        systemd-run --quiet --collect umount -l -f /mnt/ssd
        while findmnt -t cifs /mnt/ssd >/dev/null; do sleep 0.1; done
      fi
    '';
  };
in
{
  virtualisation.libvirtd = {
    onBoot = "ignore";
    onShutdown = "shutdown";
    shutdownTimeout = 120;
    hooks.qemu.windows-vm = lib.getExe hook;
    # The sandbox stops QEMU from starting the render server for Venus.
    qemu.verbatimConfig = ''
      namespaces = []
      seccomp_sandbox = 0
    '';
  };

  systemd.services.windows-vm-share = {
    serviceConfig = {
      ExecStart = lib.getExe share;
      ExecStopPost = "-${lib.getExe unshare}";
      TimeoutStopSec = 20;
    };
  };

  # Lets `windows stop` unmount the share while Windows can still answer.
  security.polkit.extraConfig = ''
    polkit.addRule(function (action, subject) {
      if (action.id == "org.freedesktop.systemd1.manage-units" &&
          action.lookup("unit") == "windows-vm-share.service" && subject.user == "hagen") {
        return polkit.Result.YES;
      }
    });
  '';

  systemd.tmpfiles.rules = [
    "w /sys/kernel/mm/transparent_hugepage/shmem_enabled - - - - advise"
  ];

  systemd.services.windows-vm = {
    wantedBy = [ "multi-user.target" ];
    requires = [ "libvirtd.service" ];
    after = [ "libvirtd.service" ];
    path = with pkgs; [
      dosfstools
      libvirt
      mtools
      util-linux
    ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      StateDirectory = "windows-vm";
      StateDirectoryMode = "0700";
      WorkingDirectory = state;
    };
    # The VM gets its own copy of the Windows bootloader, so test signing stays off outside of it.
    # The partition IDs are copied too, because the boot configuration refers to them.
    script = ''
      if [ ! -e esp.img ]; then
        esp=$(findmnt -no SOURCE /boot)
        rm -f esp.part esp.new
        truncate -s 256M esp.part
        mkfs.fat -F 32 esp.part
        mmd -i esp.part ::/EFI ::/EFI/BOOT
        mcopy -s -i esp.part /boot/EFI/Microsoft ::/EFI/
        mcopy -i esp.part /boot/EFI/Microsoft/Boot/bootmgfw.efi ::/EFI/BOOT/BOOTX64.EFI
        truncate -s 258M esp.new
        sfdisk esp.new <<EOF
      label: gpt
      label-id: $(lsblk -dno PTUUID "$esp")
      start=1MiB, size=256MiB, type=uefi, uuid=$(lsblk -dno PARTUUID "$esp")
      EOF
        dd if=esp.part of=esp.new bs=1M seek=1 conv=notrunc
        rm esp.part
        mv esp.new esp.img
      fi
      virsh define ${domain}
    '';
  };
}
