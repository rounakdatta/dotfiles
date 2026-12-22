{ config, lib, pkgs, ... }:
let
  isDarwin = pkgs.stdenv.hostPlatform.isDarwin;
  home = config.home.homeDirectory;
in
# Darwin-only: books get downloaded on trueswiftie. On NixOS and festie this
  # module is a no-op.
lib.mkIf isDarwin {
  # `shelve` puts EPUBs on the bookshelf at books.taptappers.club (homelab.setup
  # kubernetes/apps/bookshelf), where the old iPad picks them up. With no
  # arguments it takes every EPUB in ~/Downloads, uploads it with the password
  # from pass books.taptappers.club, and moves it to ~/Books.
  home.packages = [
    (pkgs.writeShellScriptBin "shelve" ''
      exec ${pkgs.python3}/bin/python3 ${./shelve.py} "$@"
    '')
  ];

  # The shelf stays on the homelab, so the iPad reaches it wherever it is and
  # whether or not this Mac is awake. This keeps a copy of it in ~/Books,
  # brought up to date every five minutes, and serves that copy, behind the
  # same password, at http://trueswiftie.local:8000/books/ (the name is
  # networking.hostName, which also sets the Bonjour one). On the same Wi-Fi,
  # the iPad reads from here with no internet and without the certificate
  # profile it needs for the homelab's HTTPS. See mirror.py.
  #
  # The first start reads the password from pass, so GPG may ask for its
  # passphrase once; it is kept in the login keychain after that.
  launchd.agents.bookshelf = {
    enable = true;
    config = {
      ProgramArguments = [ "${pkgs.python3}/bin/python3" "-I" "-u" "${./mirror.py}" "--port" "8000" "${home}/Books" ];
      # pass, and where its store is, for the first read of the password;
      # security and trash are in /usr/bin.
      EnvironmentVariables = config.programs.password-store.settings // {
        PATH = "${config.programs.password-store.package}/bin:/usr/bin:/bin";
        SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
      };
      RunAtLoad = true;
      KeepAlive = true;
      StandardOutPath = "${home}/Library/Logs/bookshelf.log";
      StandardErrorPath = "${home}/Library/Logs/bookshelf.log";
    };
  };
}
