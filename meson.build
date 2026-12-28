project('lantern', version: '0.1.0', meson_version: '>= 0.62')

app_id = 'io.github.masterovit08.Lantern'
data_dir = get_option('prefix') / get_option('datadir')
python = find_program('python3')
config = configuration_data()
config.set('python', python.full_path())
config.set('pkgdir', data_dir / 'lantern')
configure_file(
  input: 'lantern.in',
  output: 'lantern',
  configuration: config,
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)
install_subdir('lantern', install_dir: data_dir, exclude_directories: ['__pycache__'])
install_data('data' / app_id + '.desktop', install_dir: data_dir / 'applications')
install_data('lantern' / 'art' / app_id + '.svg', install_dir: data_dir / 'icons/hicolor/scalable/apps')
test('lantern', python, args: ['-m', 'unittest', 'discover', '-s', 'tests'],
     workdir: meson.project_source_root())
