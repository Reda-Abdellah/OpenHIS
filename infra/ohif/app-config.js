const settings = {
  routerBasename: '/ohif/',
  showStudyList: true,
  extensions: [],
  modes: [],
  customizationService: {},
  defaultDataSourceName: 'dicomweb',
  // The viewer shows an empty list when it cannot read the studies: say why.
  httpErrorHandler: ({ status }) => {
    if (status === 401) {
      openhisSession.warn('Your session is over: the images cannot be read.');
    } else if (status === 403) {
      openhisSession.warn('Your account is not allowed to see the images.');
    } else if (status === 0 || status >= 500) {
      openhisSession.warn('The image server does not answer. What you see may be incomplete.');
    }
  },
  dataSources: [
    {
      namespace: '@ohif/extension-default.dataSourcesModule.dicomweb',
      sourceName: 'dicomweb',
      configuration: {
        friendlyName: 'Orthanc DICOMweb',
        name: 'orthanc',
        wadoUriRoot:  '/orthanc/dicom-web',
        qidoRoot:     '/orthanc/dicom-web',
        wadoRoot:     '/orthanc/dicom-web',
        qidoSupportsIncludeField: false,
        imageRendering:     'wadors',
        thumbnailRendering: 'wadors',
        enableStudyLazyLoad: true,
        supportsFuzzyMatching: false,
        supportsWildcard: true,
        dicomUploadEnabled: true,
      },
    },
  ],
};

// The viewer calls this function and waits for it before it asks for the images.
// Parts of it read the settings from window.config instead: hence both.
window.config = Object.assign(async () => {
  await new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = '/session.js';
    script.onload = resolve;
    script.onerror = reject;
    document.head.append(script);
  });
  await openhisSession.ready.catch((error) => openhisSession.warn(error.message));
  return settings;
}, settings);
