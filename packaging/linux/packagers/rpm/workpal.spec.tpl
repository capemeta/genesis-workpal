%define debug_package %{nil}
%define _build_id_links none
AutoReqProv: no

Name:           workpal
Version:        @VERSION@
Release:        1%{?dist}
Summary:        启元AI WorkPal — 多智能体协同办公桌面应用
License:        Proprietary
URL:            https://github.com/capemeta/genesis-workpal
BuildArch:      @RPM_ARCH@
Requires:       @RPM_REQUIRES@

%description
WorkPal desktop client packaged for Linux (@TARGET_DISPLAY_NAME@).
Includes Electron shell, bundled Python 3.12 backend, Node.js runtime,
and built-in Linux IME/desktop compatibility defaults.

%install
rm -rf %{buildroot}
mkdir -p %{buildroot}/opt/workpal
mkdir -p %{buildroot}/usr/bin
mkdir -p %{buildroot}/usr/share/applications
cp -a "@PAYLOAD_DIR@/." %{buildroot}/opt/workpal/
ln -s /opt/workpal/workpal-launcher.sh %{buildroot}/usr/bin/workpal
install -m 0644 "@DESKTOP_FILE@" %{buildroot}/usr/share/applications/workpal.desktop
for size in 32 48 64 128; do
    src_icon="@ICON_DIR@/logo@${size}x${size}.png"
    if [ -f "$src_icon" ]; then
        install -d %{buildroot}/usr/share/icons/hicolor/${size}x${size}/apps
        install -m 0644 "$src_icon" %{buildroot}/usr/share/icons/hicolor/${size}x${size}/apps/workpal.png
    fi
done

%post
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi

%files
%defattr(-,root,root,-)
/opt/workpal
/usr/bin/workpal
/usr/share/applications/workpal.desktop
/usr/share/icons/hicolor/*/apps/workpal.png
