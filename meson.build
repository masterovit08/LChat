project('lchat', version: '0.1.0', meson_version: '>= 0.62')

app_id = 'io.github.ilrez.LChat'
data_dir = get_option('prefix') / get_option('datadir')
python = find_program('python3')
config = configuration_data()
config.set('python', python.full_path())
config.set('pkgdir', data_dir / 'lchat')
configure_file(
  input: 'lchat.in',
  output: 'lchat',
  configuration: config,
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)
install_subdir('lchat', install_dir: data_dir, exclude_directories: ['__pycache__'])
install_data('data' / app_id + '.desktop', install_dir: data_dir / 'applications')
install_data('lchat' / 'art' / app_id + '.svg', install_dir: data_dir / 'icons/hicolor/scalable/apps')
test('lchat', python, args: ['-m', 'unittest', 'discover', '-s', 'tests'],
     workdir: meson.project_source_root())
